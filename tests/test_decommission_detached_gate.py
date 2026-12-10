"""#629: decommission refuses unless every ManagedCluster it would delete is Available=Unknown.

Runbook Step 14.3 STOPs a decommission while a ManagedCluster still reports to the old
hub: deleting it uninstalls its workloads. These tests drive ``Decommission`` through
fakes only. The gate is pinned:

* before the first destructive substep (Observability) and before the first prompt, so
  ``--non-interactive`` and a dry run cannot skip it, and a refusal deletes nothing;
* on exactly the set the ManagedCluster teardown deletes (``local-cluster`` excluded);
* reading once and never waiting: the integrated switchover waits beforehand, read-only,
  through ``wait_for_detached_managed_clusters``, bounded by the lease and never past
  1800 s, and only while every blocker is a connected agent; that pre-wait decides nothing;
* once more, one read and no wait, after the prompts and before the first delete;
* again at each ManagedCluster delete, where a refusal stops the substep, and the DELETE
  is bound to the resourceVersion that was judged.
"""

from __future__ import annotations

import argparse
import copy
import inspect
import logging
from types import SimpleNamespace
from unittest.mock import Mock, patch

import pytest

import acm_switchover
from lib.cli_outcomes import CliOperationHooks, run_operation_mode
from lib.decommission_outcome import DecommissionRefusal, DecommissionResult, SubstepExecution, SubstepOutcome
from lib.exceptions import DecommissionRefused, PreconditionConflict, SwitchoverError, TargetDisappeared
from lib.report_artifacts import build_operation_report
from lib.run_record import RunRecord
from lib.strict_read import StrictReadOutcome, StrictReadStatus
from lib.teardown_record import TeardownPhase, TeardownRecord
from lib.utils import StateManager
from modules.decommission import Decommission
from modules.finalization import Finalization

CONTEXT = "old-hub"
API_SERVER = "https://api.old.example:6443"
HUB = f"hub context '{CONTEXT}' (API server {API_SERVER})"
AVAILABLE = "ManagedClusterConditionAvailable"


def _mc(name, available="Unknown", *, deleting=False, lease=None, uid=None):
    item = {
        "apiVersion": "cluster.open-cluster-management.io/v1",
        "kind": "ManagedCluster",
        "metadata": {"name": name, "uid": uid or f"uid-{name}", "resourceVersion": "3"},
    }
    if deleting:
        item["metadata"]["deletionTimestamp"] = "2026-12-08T10:00:00Z"
    if lease is not None:
        item["spec"] = {"leaseDurationSeconds": lease}
    if available is not None:
        item["status"] = {"conditions": [{"type": AVAILABLE, "status": available}]}
    return item


def _items(*items):
    return StrictReadOutcome(status=StrictReadStatus.ITEMS, items=list(items), resource_version="mc-1")


ERROR = StrictReadOutcome(status=StrictReadStatus.ERROR, reason="forbidden")
CRD_ABSENT = StrictReadOutcome(status=StrictReadStatus.CRD_ABSENT)


class _GateHub:
    """A source hub that answers only the gate's strict ManagedCluster LIST.

    Each LIST takes the next scripted inventory; the last one repeats. Every other API
    use fails the test, so a refusal provably issued no delete, no Observability read
    and no other request.
    """

    def __init__(self, *inventories):
        self.context = CONTEXT
        self.api_server = API_SERVER
        self._inventories = list(inventories)
        self.list_calls = 0

    def list_managed_clusters_strict(self):
        self.list_calls += 1
        if len(self._inventories) > 1:
            return self._inventories.pop(0)
        return self._inventories[0]

    def __getattr__(self, name):
        raise AssertionError(f"the detached gate must not call {name}")


class _Clock:
    """``lib.waiter`` time and the pre-wait's monotonic clock, advanced only by their sleeps."""

    def __init__(self):
        self.now = 0.0
        self.sleeps = []

    def time(self):
        return self.now

    def sleep(self, seconds):
        self.sleeps.append(seconds)
        self.now += seconds


@pytest.fixture
def clock(monkeypatch):
    fake = _Clock()
    monkeypatch.setattr("lib.waiter.time.time", fake.time)
    monkeypatch.setattr("lib.waiter.time.sleep", fake.sleep)
    # The pre-wait keeps its own monotonic deadline, as the collection's module does.
    monkeypatch.setattr("modules.decommission.time", SimpleNamespace(monotonic=fake.time, sleep=fake.sleep))
    return fake


@pytest.fixture
def no_sleep(monkeypatch):
    def refuse(_seconds):
        raise AssertionError("this path must never wait")

    monkeypatch.setattr("lib.waiter.time.sleep", refuse)


def _decommission(hub, tmp_path, *, has_observability=True, dry_run=False):
    return Decommission(
        hub,
        has_observability,
        run_record=RunRecord(StateManager(str(tmp_path / "state.json"))),
        dry_run=dry_run,
    )


def _pre_wait_then_decommission(decommission):
    """The integrated order: the read-only pre-wait, then (after the caller's evidence
    check) ``decommission()``, whose gate reads once and decides."""
    decommission.wait_for_detached_managed_clusters()
    return decommission.decommission(interactive=False)


def _stub_substeps(decommission):
    """Replace the three families with recorders, so 'proceeds' is visible."""
    for name in ("teardown_observability", "teardown_managed_clusters", "teardown_multiclusterhub"):
        setattr(
            decommission, name, Mock(name=name, return_value=SubstepExecution(SubstepOutcome.COMPLETED, changed=True))
        )
    return decommission


def _substep_calls(decommission):
    return [
        name
        for name in ("teardown_observability", "teardown_managed_clusters", "teardown_multiclusterhub")
        if getattr(decommission, name).called
    ]


# ------------------------------------------------------------------------------ the gate


@pytest.mark.unit
class TestTheGateRefusesBeforeAnyDelete:
    @pytest.mark.parametrize(
        "cluster, state, text",
        [
            (_mc("spoke-a", "True"), "connected_true", "Available=True, still connected to this hub: spoke-a"),
            (
                _mc("spoke-a", "False"),
                "connected_false",
                "Available=False, its agent still reports to this hub: spoke-a",
            ),
            (
                _mc("spoke-a", None),
                "never_joined",
                "no ManagedClusterConditionAvailable condition, so this hub cannot show them detached "
                "(before removing one by hand, confirm on that cluster that its klusterlet no longer "
                "reports to this hub): spoke-a",
            ),
        ],
        ids=["available-true", "available-false", "no-condition"],
    )
    def test_a_cluster_that_is_not_unknown_refuses_with_zero_requests_beyond_the_list(
        self, tmp_path, no_sleep, cluster, state, text, caplog
    ):
        hub = _GateHub(_items(_mc("local-cluster", "True"), _mc("spoke-ok"), cluster))
        decommission = _decommission(hub, tmp_path)

        with caplog.at_level(logging.ERROR, logger="acm_switchover"):
            result = decommission.decommission(interactive=False)

        assert hub.list_calls == 1
        assert result.succeeded is False
        assert result.changed is False
        assert result.substeps == {}
        assert result.not_attempted == ("observability", "managed_clusters", "multiclusterhub")
        assert result.refusal.reason == "managed_clusters_not_detached"
        assert result.refusal.clusters == (("spoke-a", state), ("spoke-ok", "detached"))
        message = result.refusal.message
        assert message.startswith(f"Decommission refused on {HUB}. Nothing was deleted.")
        assert text in message
        assert "Step 14.3" in message and "uninstalls its workloads" in message
        assert "Check that this is the old hub and that these clusters are Available on the new hub" in message
        assert message in caplog.text
        assert decommission.run_record.all_teardown_records() == {}
        assert any("refused (managed_clusters_not_detached)" in line for line in result.summary_lines())

    @pytest.mark.parametrize("inventory", [ERROR, _items({"metadata": {"name": ""}}), _items(_mc("a", "maybe"))])
    def test_an_unreadable_or_malformed_list_refuses_and_deletes_nothing(self, tmp_path, no_sleep, inventory):
        hub = _GateHub(inventory)
        decommission = _decommission(hub, tmp_path)

        result = decommission.decommission(interactive=False)

        assert result.succeeded is False
        assert result.refusal.reason == "managed_cluster_inventory_unverifiable"
        assert result.refusal.clusters == ()
        assert f"Decommission refused on {HUB}. Nothing was deleted." in result.refusal.message
        assert "could not be read or is malformed" in result.refusal.message

    def test_the_gate_runs_before_the_observability_substep(self, tmp_path, no_sleep):
        hub = _GateHub(_items(_mc("spoke-a", "True")))
        decommission = _stub_substeps(_decommission(hub, tmp_path, has_observability=True))

        decommission.decommission(interactive=False)

        assert _substep_calls(decommission) == []

    @patch("modules.decommission.confirm_action")
    def test_the_gate_runs_before_the_first_prompt(self, confirm, tmp_path, no_sleep):
        hub = _GateHub(_items(_mc("spoke-a", "True")))

        result = _decommission(hub, tmp_path).decommission(interactive=True)

        confirm.assert_not_called()
        assert result.refusal is not None

    def test_non_interactive_does_not_bypass_it(self, tmp_path, no_sleep):
        # The CLI maps --non-interactive to interactive=False.
        hub = _GateHub(_items(_mc("spoke-a", "True")))
        assert _decommission(hub, tmp_path).decommission(interactive=False).refusal is not None

    def test_a_dry_run_refuses_with_the_same_message_and_reads_nothing_else(self, tmp_path, no_sleep):
        (tmp_path / "live").mkdir()
        (tmp_path / "dry").mkdir()
        live = _decommission(_GateHub(_items(_mc("spoke-a", "True"))), tmp_path / "live")
        preview = _decommission(_GateHub(_items(_mc("spoke-a", "True"))), tmp_path / "dry", dry_run=True)

        live_result = live.decommission(interactive=False)
        preview_result = preview.decommission(interactive=False)

        assert preview_result.succeeded is False
        assert preview_result.would_change is False
        assert preview_result.refusal == live_result.refusal


@pytest.mark.unit
class TestTheGatePasses:
    def test_all_unknown_proceeds_through_every_substep(self, tmp_path, no_sleep):
        hub = _GateHub(_items(_mc("spoke-a"), _mc("spoke-b")))
        decommission = _stub_substeps(_decommission(hub, tmp_path))

        result = decommission.decommission(interactive=False)

        assert result.succeeded is True
        assert result.refusal is None
        assert _substep_calls(decommission) == [
            "teardown_observability",
            "teardown_managed_clusters",
            "teardown_multiclusterhub",
        ]

    def test_local_cluster_at_true_is_not_judged(self, tmp_path, no_sleep):
        hub = _GateHub(_items(_mc("local-cluster", "True"), _mc("spoke-a")))
        decommission = _stub_substeps(_decommission(hub, tmp_path))

        assert decommission.decommission(interactive=False).succeeded is True

    def test_an_object_already_being_deleted_does_not_block_and_is_listed(self, tmp_path, no_sleep, caplog):
        hub = _GateHub(_items(_mc("spoke-a", "True", deleting=True), _mc("spoke-b")))
        decommission = _stub_substeps(_decommission(hub, tmp_path))

        with caplog.at_level(logging.INFO, logger="acm_switchover"):
            result = decommission.decommission(interactive=False)

        assert result.succeeded is True
        assert "ManagedClusters already deleting: spoke-a" in caplog.text
        assert "2 ManagedCluster(s) judged (local-cluster excluded): 1 Available=Unknown, 1 already deleting" in (
            caplog.text
        )

    def test_a_hub_with_only_local_cluster_passes(self, tmp_path, no_sleep):
        decommission = _stub_substeps(_decommission(_GateHub(_items(_mc("local-cluster", "True"))), tmp_path))
        assert decommission.decommission(interactive=False).succeeded is True

    def test_a_proven_absent_crd_passes_only_with_a_managed_cluster_teardown_record(self, tmp_path, no_sleep):
        # M5: an earlier run's record is what makes an unserved kind a pass.
        decommission = _stub_substeps(_decommission(_GateHub(CRD_ABSENT), tmp_path))
        decommission.run_record.record_teardown_phase(
            TeardownRecord(key=_mc_key("spoke-a"), expected_uid="uid-spoke-a", phase=TeardownPhase.DELETE_STARTED)
        )

        assert decommission.decommission(interactive=False).refusal is None

    @pytest.mark.parametrize(
        "record_key",
        [
            None,
            "cluster.open-cluster-management.io/v1/ManagedCluster//local-cluster",
            # Decommission never writes a namespaced ManagedCluster key; only an edited state
            # file can. The collection's pattern requires the empty segment too.
            "cluster.open-cluster-management.io/v1/ManagedCluster/default/spoke-a",
        ],
        ids=["no-record", "only-local-cluster", "namespaced-key"],
    )
    def test_a_proven_absent_crd_without_records_refuses_before_any_delete(self, tmp_path, no_sleep, record_key):
        decommission = _stub_substeps(_decommission(_GateHub(CRD_ABSENT), tmp_path))
        if record_key is not None:
            decommission.run_record.record_teardown_phase(
                TeardownRecord(key=record_key, expected_uid="uid-x", phase=TeardownPhase.DELETE_STARTED)
            )

        result = decommission.decommission(interactive=False)

        assert result.refusal.reason == "managed_cluster_inventory_unverifiable"
        assert f"Decommission refused on {HUB}. Nothing was deleted." in result.refusal.message
        assert _substep_calls(decommission) == []

    def test_the_gate_judges_exactly_the_names_the_teardown_deletes(self, tmp_path, no_sleep):
        inventory = _items(_mc("local-cluster", "True"), _mc("b"), _mc("a", deleting=True), _mc("c"))
        decommission = _decommission(_GateHub(inventory), tmp_path)

        judged = [name for name, _state in decommission._judge_detachment().states]

        assert judged == sorted(decommission._managed_cluster_live_names_from_inventory(inventory))


@pytest.mark.unit
class TestHubIdentityInBannerAndPrompts:
    @patch("modules.decommission.confirm_action", return_value=False)
    def test_the_banner_and_every_prompt_name_the_hub_and_the_counts(self, confirm, tmp_path, no_sleep, caplog):
        hub = _GateHub(_items(_mc("local-cluster", "True"), _mc("spoke-a")))
        decommission = _decommission(hub, tmp_path)

        with caplog.at_level(logging.WARNING, logger="acm_switchover"):
            decommission.decommission(interactive=True)

        assert f"Target: {HUB}" in caplog.text
        prompt = confirm.call_args.args[0]
        assert HUB in prompt
        assert "1 ManagedCluster(s) judged (local-cluster excluded): 1 Available=Unknown" in prompt

    def test_every_substep_prompt_names_the_hub_and_the_cluster_prompt_the_counts(self, tmp_path, no_sleep):
        decommission = _decommission(_GateHub(_items(_mc("spoke-a"))), tmp_path)
        decommission._require_detached_managed_clusters()

        for substep in Decommission._SUBSTEPS:
            assert HUB in decommission._substep_prompt(substep)
        assert "1 Available=Unknown" in decommission._substep_prompt("managed_clusters")

    def test_a_client_without_a_context_or_server_says_unknown(self, tmp_path):
        decommission = _decommission(Mock(), tmp_path)
        assert decommission._hub_label() == "hub context 'unknown' (API server unknown)"


# ----------------------------------------------------------------------- the pre-wait


@pytest.mark.unit
class TestTheIntegratedPreWait:
    """P1: the wait runs before the integrated evidence check, read-only, and decides nothing."""

    def test_a_cluster_that_turns_unknown_during_the_pre_wait_lets_the_gate_pass(self, tmp_path, clock):
        hub = _GateHub(
            _items(_mc("spoke-a", "True")),
            _items(_mc("spoke-a", "True")),
            _items(_mc("spoke-a", "True")),
            _items(_mc("spoke-a")),
        )
        decommission = _stub_substeps(_decommission(hub, tmp_path))

        decommission.wait_for_detached_managed_clusters()

        # As the collection's wait: the first read is the first observation, and every
        # re-read follows one poll interval.
        assert clock.sleeps == [15, 15, 15]
        assert clock.now == 45
        assert _substep_calls(decommission) == [], "the pre-wait deletes nothing"
        result = decommission.decommission(interactive=False)
        assert result.succeeded is True
        assert _substep_calls(decommission)[0] == "teardown_observability"
        assert clock.now == 45, "decommission() itself never waits"

    def test_a_pre_wait_that_reaches_its_bound_ends_in_the_gates_ordinary_refusal(self, tmp_path, clock, caplog):
        hub = _GateHub(_items(_mc("spoke-a", "True", lease=30), _mc("spoke-b", "False", lease=90)))
        decommission = _stub_substeps(_decommission(hub, tmp_path))

        with caplog.at_level(logging.WARNING, logger="acm_switchover"):
            decommission.wait_for_detached_managed_clusters()

        bound = 5 * 90 + 60
        assert clock.now == pytest.approx(bound)
        assert f"did not all become Available=Unknown within {bound} s. The detached check decides." in caplog.text
        result = decommission.decommission(interactive=False)
        assert result.succeeded is False
        assert result.refusal.reason == "managed_clusters_not_detached"
        assert result.refusal.message.startswith(f"Decommission refused on {HUB}. Nothing was deleted.")
        assert "within" not in result.refusal.message, "the gate read once; it did not wait"
        assert clock.now == pytest.approx(bound)
        assert _substep_calls(decommission) == []

    def test_a_read_that_ends_past_the_bound_still_counts_when_every_cluster_is_unknown(self, tmp_path, clock):
        class _SlowHub(_GateHub):
            # The third read takes 200 s, as on a slow API server: it starts 30 s in, ends
            # 230 s in, past the 210 s bound (5 * 30 + 60), and reports every blocker Unknown.
            def list_managed_clusters_strict(self):
                if self.list_calls == 2:
                    clock.now += 200
                return super().list_managed_clusters_strict()

        hub = _SlowHub(
            _items(_mc("spoke-a", "True", lease=30)),
            _items(_mc("spoke-a", "True", lease=30)),
            _items(_mc("spoke-a", lease=30)),
        )
        decommission = _stub_substeps(_decommission(hub, tmp_path))

        result = _pre_wait_then_decommission(decommission)

        assert clock.now == pytest.approx(230)
        assert clock.sleeps == [15, 15]
        assert result.succeeded is True
        assert _substep_calls(decommission) == [
            "teardown_observability",
            "teardown_managed_clusters",
            "teardown_multiclusterhub",
        ]

    def test_a_read_that_ends_past_the_bound_still_pending_is_the_last_one(self, tmp_path, clock, caplog):
        class _SlowHub(_GateHub):
            # The third read takes 200 s: it starts 30 s in and ends 230 s in, past the
            # 210 s bound, with the cluster still connected. No read starts after it.
            def list_managed_clusters_strict(self):
                if self.list_calls == 2:
                    clock.now += 200
                return super().list_managed_clusters_strict()

        hub = _SlowHub(_items(_mc("spoke-a", "True", lease=30)))
        decommission = _stub_substeps(_decommission(hub, tmp_path))

        with caplog.at_level(logging.WARNING, logger="acm_switchover"):
            decommission.wait_for_detached_managed_clusters()

        assert hub.list_calls == 3
        assert clock.now == pytest.approx(230)
        assert clock.sleeps == [15, 15]
        assert "did not all become Available=Unknown within 210 s. The detached check decides." in caplog.text
        result = decommission.decommission(interactive=False)
        assert hub.list_calls == 4, "the gate's one fresh read"
        assert result.refusal.reason == "managed_clusters_not_detached"
        assert _substep_calls(decommission) == []

    def test_a_missing_or_zero_lease_counts_as_sixty_seconds(self, tmp_path, clock):
        hub = _GateHub(_items(_mc("spoke-a", "True", lease=0), _mc("spoke-b", "False")))
        _stub_substeps(_decommission(hub, tmp_path)).wait_for_detached_managed_clusters()

        assert clock.now == pytest.approx(360)

    @pytest.mark.parametrize(
        "after, refused",
        [(_items(_mc("spoke-a")), None), (ERROR, "managed_cluster_inventory_unverifiable")],
        ids=["gate-read-passes", "gate-read-unreadable"],
    )
    def test_an_unreadable_read_stops_the_pre_wait_at_once_and_the_gate_decides(self, tmp_path, clock, after, refused):
        hub = _GateHub(_items(_mc("spoke-a", "True")), ERROR, after)
        decommission = _stub_substeps(_decommission(hub, tmp_path))

        decommission.wait_for_detached_managed_clusters()

        assert clock.sleeps == [15], "stopped at the first re-read, which could not be read"
        assert hub.list_calls == 2
        result = decommission.decommission(interactive=False)
        if refused is None:
            assert result.succeeded is True
        else:
            assert result.refusal.reason == refused
            assert _substep_calls(decommission) == []

    @pytest.mark.parametrize(
        "inventory",
        [_items(_mc("spoke-a", None)), _items(_mc("spoke-a", "True"), _mc("spoke-b", None))],
        ids=["no-condition-alone", "no-condition-beside-true"],
    )
    def test_a_cluster_with_no_available_condition_stops_it_at_once(self, tmp_path, clock, inventory):
        # M3: a cluster with no Available condition does not get one by waiting.
        hub = _GateHub(inventory)
        decommission = _stub_substeps(_decommission(hub, tmp_path))

        result = _pre_wait_then_decommission(decommission)

        assert clock.now == 0
        assert hub.list_calls == 2, "the pre-wait's one read and the gate's one read"
        assert result.refusal.reason == "managed_clusters_not_detached"
        assert ("spoke-a" if len(inventory.items) == 1 else "spoke-b", "never_joined") in result.refusal.clusters
        assert _substep_calls(decommission) == []

    def test_a_blocker_that_cannot_detach_during_the_pre_wait_stops_it_at_once(self, tmp_path, clock):
        hub = _GateHub(
            _items(_mc("spoke-a", "True")),
            _items(_mc("spoke-a", "True"), _mc("spoke-new", None)),
        )
        decommission = _stub_substeps(_decommission(hub, tmp_path))

        decommission.wait_for_detached_managed_clusters()

        assert clock.sleeps == [15], "stopped at the re-read that found it, one poll interval in"
        assert hub.list_calls == 2
        result = decommission.decommission(interactive=False)
        assert result.refusal.clusters == (("spoke-a", "connected_true"), ("spoke-new", "never_joined"))
        assert "within" not in result.refusal.message

    def test_the_bound_is_capped_at_1800_seconds(self, tmp_path, clock):
        hub = _GateHub(_items(_mc("spoke-a", "True", lease=600)))
        _decommission(hub, tmp_path).wait_for_detached_managed_clusters()

        assert clock.now == pytest.approx(1800)

    def test_the_bound_is_fixed_at_the_first_read(self, tmp_path, clock):
        hub = _GateHub(_items(_mc("spoke-a", "True", lease=30)), _items(_mc("spoke-a", "True", lease=600)))
        _decommission(hub, tmp_path).wait_for_detached_managed_clusters()

        assert clock.now == pytest.approx(210)

    def test_a_pass_on_the_first_read_never_waits(self, tmp_path, no_sleep):
        hub = _GateHub(_items(_mc("spoke-a")))
        _decommission(hub, tmp_path).wait_for_detached_managed_clusters()

        assert hub.list_calls == 1

    def test_a_dry_run_never_waits_or_reads(self, tmp_path, no_sleep):
        hub = _GateHub(_items(_mc("spoke-a", "True")), _items(_mc("spoke-a")))

        _decommission(hub, tmp_path, dry_run=True).wait_for_detached_managed_clusters()

        assert hub.list_calls == 0

    def test_decommission_itself_never_waits(self, tmp_path, no_sleep):
        hub = _GateHub(_items(_mc("spoke-a", "True")), _items(_mc("spoke-a")))

        result = _decommission(hub, tmp_path).decommission(interactive=False)

        assert result.refusal.reason == "managed_clusters_not_detached"
        assert "within" not in result.refusal.message
        assert hub.list_calls == 1

    def test_the_constructor_takes_no_wait_request(self):
        assert "wait_for_detached_managed_clusters" not in inspect.signature(Decommission).parameters
        assert not any("wait" in name for name in inspect.signature(Decommission).parameters)


# ------------------------------------------------------------------------- the recheck


@pytest.mark.unit
class TestTheRecheckBeforeTheFirstDelete:
    def test_a_cluster_that_reconnects_during_the_prompts_is_refused_before_any_delete(self, tmp_path, no_sleep):
        hub = _GateHub(_items(_mc("spoke-a")))
        decommission = _stub_substeps(_decommission(hub, tmp_path))
        prompts = []

        def answer(prompt, default=False):
            prompts.append(prompt)
            if len(prompts) == 2:
                # spoke-a reconnects while the first substep's prompt waits for an answer.
                hub._inventories = [_items(_mc("spoke-a", "True"))]
            return True

        with patch("modules.decommission.confirm_action", side_effect=answer):
            result = decommission.decommission(interactive=True)

        assert len(prompts) == 2, "the overall prompt and the first substep prompt"
        assert "MultiClusterObservability" in prompts[1]
        assert hub.list_calls == 2
        assert _substep_calls(decommission) == []
        assert result.substeps == {}
        assert result.not_attempted == ("observability", "managed_clusters", "multiclusterhub")
        assert result.changed is False
        assert result.refusal.reason == "managed_clusters_not_detached"
        assert result.refusal.message.startswith(f"Decommission refused on {HUB}. Nothing was deleted.")

    def test_non_interactive_rechecks_too(self, tmp_path, no_sleep):
        hub = _GateHub(_items(_mc("spoke-a")), _items(_mc("spoke-a", "True")))
        decommission = _stub_substeps(_decommission(hub, tmp_path))

        result = decommission.decommission(interactive=False)

        assert hub.list_calls == 2
        assert result.refusal.reason == "managed_clusters_not_detached"
        assert _substep_calls(decommission) == []

    def test_the_recheck_reads_once_and_never_waits(self, tmp_path, clock):
        hub = _GateHub(
            _items(_mc("spoke-a", "True")),
            _items(_mc("spoke-a", "True")),
            _items(_mc("spoke-a")),
            _items(_mc("spoke-a")),
            _items(_mc("spoke-a", "True")),
        )
        decommission = _stub_substeps(_decommission(hub, tmp_path))

        result = _pre_wait_then_decommission(decommission)

        assert clock.sleeps == [15, 15], "only the integrated pre-wait slept"
        assert hub.list_calls == 5
        assert result.refusal.reason == "managed_clusters_not_detached"
        assert "within" not in result.refusal.message
        assert _substep_calls(decommission) == []

    def test_the_recheck_runs_once_however_many_substeps_run(self, tmp_path, no_sleep):
        hub = _GateHub(_items(_mc("spoke-a")))
        decommission = _stub_substeps(_decommission(hub, tmp_path))

        assert decommission.decommission(interactive=False).succeeded is True
        assert hub.list_calls == 2


# ------------------------------------------------------------------- the per-delete check


class _RaceHub(_GateHub):
    """The gate and the family LIST see every cluster Unknown; named reads may differ."""

    def __init__(self, inventory, named):
        super().__init__(inventory)
        self.named = {name: list(objects) for name, objects in named.items()}
        self.deleted = []
        self.named_reads = []

    def list_custom_resources_strict(self, group, version, plural, namespace=None, label_selector=None):
        assert plural in ("clusterdeployments", "multiclusterhubs")
        return StrictReadOutcome(status=StrictReadStatus.ITEMS, items=[], resource_version="1")

    def get_custom_resource_strict(self, group, version, plural, name, namespace=None):
        if plural != "managedclusters":
            return StrictReadOutcome(status=StrictReadStatus.OBJECT_ABSENT)
        self.named_reads.append(name)
        if name in self.deleted:
            return StrictReadOutcome(status=StrictReadStatus.OBJECT_ABSENT)
        objects = self.named[name]
        resource = objects.pop(0) if len(objects) > 1 else objects[0]
        return StrictReadOutcome(status=StrictReadStatus.ITEMS, resource=resource, resource_version="3")

    def delete_custom_resource_preconditioned(self, group, version, plural, name, uid, namespace=None, **_):
        self.deleted.append(name)


@pytest.mark.unit
class TestThePerDeleteCheck:
    def _race(self, tmp_path, b_now):
        inventory = _items(_mc("a"), _mc("b"), _mc("c"))
        hub = _RaceHub(inventory, {"a": [_mc("a")], "b": [b_now], "c": [_mc("c")]})
        return hub, _decommission(hub, tmp_path, has_observability=False)

    @pytest.mark.parametrize(
        "b_now, state",
        [
            (_mc("b", "True"), "connected_true"),
            (_mc("b", "False"), "connected_false"),
            (_mc("b", None), "never_joined"),
            (
                {"metadata": {"name": "b", "uid": "uid-b", "resourceVersion": "3"}, "status": {"conditions": "bad"}},
                "unverifiable",
            ),
        ],
        ids=["became-true", "became-false", "lost-its-condition", "malformed-status"],
    )
    def test_a_cluster_that_reconnects_after_the_gate_stops_the_substep(self, tmp_path, no_sleep, b_now, state):
        hub, decommission = self._race(tmp_path, b_now)

        result = decommission.decommission(interactive=False)

        assert hub.deleted == ["a"], "b is refused and c, after it, is never deleted"
        assert "c" not in hub.named_reads
        assert result.succeeded is False
        assert result.changed is True, "a's accepted delete is still reported"
        assert result.substeps == {
            "observability": SubstepOutcome.NOT_REQUESTED,
            "managed_clusters": SubstepOutcome.FAILED,
        }
        assert result.not_attempted == ("multiclusterhub",)
        assert result.refusal.reason == "managed_cluster_no_longer_detached"
        assert result.refusal.clusters == (("b", state),)
        assert result.refusal.message.startswith(f"Delete of ManagedCluster b refused on {HUB}")
        assert "deleted no further ManagedCluster" in result.refusal.message
        key = "cluster.open-cluster-management.io/v1/ManagedCluster//b"
        assert decommission.run_record.teardown_record(key) is None, "refused before any durable write"

    def test_an_object_being_deleted_at_its_delete_is_not_refused(self, tmp_path, no_sleep):
        hub, decommission = self._race(tmp_path, _mc("b", "True", deleting=True))

        execution = decommission.teardown_managed_clusters()

        assert execution.outcome is SubstepOutcome.COMPLETED
        assert hub.deleted == ["a", "b", "c"]

    def test_ordinary_per_target_failures_still_aggregate_survivors(self, tmp_path, no_sleep):
        hub, decommission = self._race(tmp_path, _mc("b"))
        hub.named["b"] = [_mc("b", uid="uid-replacement")]
        decommission.run_record.record_teardown_phase = Mock(wraps=decommission.run_record.record_teardown_phase)
        from lib.teardown_record import TeardownPhase, TeardownRecord

        decommission.run_record.record_teardown_phase(
            TeardownRecord(
                key="cluster.open-cluster-management.io/v1/ManagedCluster//b",
                expected_uid="uid-b",
                phase=TeardownPhase.DELETE_STARTED,
            )
        )

        execution = decommission.teardown_managed_clusters()

        assert execution.outcome is SubstepOutcome.FAILED
        assert execution.refusal is None
        assert hub.deleted == ["a", "c"], "a replaced object is a survivor; the loop continues past it"


def _mc_key(name):
    return f"cluster.open-cluster-management.io/v1/ManagedCluster//{name}"


def _rv(item, resource_version, uid=None):
    item = copy.deepcopy(item)
    item["metadata"]["resourceVersion"] = resource_version
    if uid is not None:
        item["metadata"]["uid"] = uid
    return item


class _ServerHub(_GateHub):
    """Named reads and DELETEs against one stored object per name.

    The DELETE enforces its UID and resourceVersion preconditions as the API server
    does. ``race`` runs just before each DELETE lands and may change the stored object,
    as a concurrent writer would between the judged read and the DELETE.
    """

    def __init__(self, inventory, objects, race=None):
        super().__init__(inventory)
        self.objects = {name: copy.deepcopy(item) for name, item in objects.items()}
        self.race = race or (lambda hub, name, attempt: None)
        self.deletes = []
        self.reads = []

    def list_custom_resources_strict(self, group, version, plural, namespace=None, label_selector=None):
        assert plural in ("clusterdeployments", "multiclusterhubs")
        return StrictReadOutcome(status=StrictReadStatus.ITEMS, items=[], resource_version="1")

    def get_custom_resource_strict(self, group, version, plural, name, namespace=None):
        if plural == "managedclusters":
            self.reads.append(name)
        stored = self.objects.get(name) if plural == "managedclusters" else None
        if stored is None:
            return StrictReadOutcome(status=StrictReadStatus.OBJECT_ABSENT)
        return StrictReadOutcome(
            status=StrictReadStatus.ITEMS,
            resource=copy.deepcopy(stored),
            resource_version=stored["metadata"].get("resourceVersion"),
        )

    def delete_custom_resource_preconditioned(
        self, group, version, plural, name, *, uid, resource_version=None, namespace=None, timeout_seconds=None
    ):
        attempt = sum(1 for deleted, _uid, _rv in self.deletes if deleted == name) + 1
        self.deletes.append((name, uid, resource_version))
        self.race(self, name, attempt)
        stored = self.objects.get(name)
        if stored is None:
            raise TargetDisappeared(f"{name} is gone")
        if stored["metadata"]["uid"] != uid or (
            resource_version is not None and stored["metadata"].get("resourceVersion") != resource_version
        ):
            raise PreconditionConflict(f"{name} precondition failed")
        del self.objects[name]


def _replace_on(attempts, replacement):
    def race(hub, name, attempt):
        if name == "b" and attempt in attempts:
            hub.objects["b"] = copy.deepcopy(replacement(attempt))

    return race


@pytest.mark.unit
class TestTheDeleteIsBoundToTheJudgedObject:
    """H2: the DELETE carries the UID and the resourceVersion of the read that was judged."""

    def _run(self, tmp_path, race=None):
        objects = {"a": _mc("a"), "b": _mc("b"), "c": _mc("c")}
        hub = _ServerHub(_items(*objects.values()), objects, race=race)
        decommission = _decommission(hub, tmp_path, has_observability=False)
        return hub, decommission, decommission.teardown_managed_clusters()

    def test_an_unchanged_unknown_cluster_is_deleted_with_both_preconditions(self, tmp_path, no_sleep):
        hub, _decommission_, execution = self._run(tmp_path)

        assert execution.outcome is SubstepOutcome.COMPLETED
        assert hub.deletes == [("a", "uid-a", "3"), ("b", "uid-b", "3"), ("c", "uid-c", "3")]

    def test_a_conflict_whose_re_read_shows_true_refuses_without_a_second_delete(self, tmp_path, no_sleep):
        hub, decommission, execution = self._run(tmp_path, _replace_on({1}, lambda _n: _rv(_mc("b", "True"), "4")))

        assert [entry for entry in hub.deletes if entry[0] == "b"] == [("b", "uid-b", "3")]
        assert "c" in hub.objects, "the family stopped: c is never deleted"
        assert execution.outcome is SubstepOutcome.FAILED
        assert execution.changed is True, "a's accepted delete is still reported"
        assert execution.refusal.reason == "managed_cluster_no_longer_detached"
        assert execution.refusal.clusters == (("b", "connected_true"),)

    def test_a_conflict_whose_re_read_is_still_unknown_retries_with_the_new_version(self, tmp_path, no_sleep):
        hub, _decommission_, execution = self._run(tmp_path, _replace_on({1}, lambda _n: _rv(_mc("b"), "4")))

        assert [entry for entry in hub.deletes if entry[0] == "b"] == [("b", "uid-b", "3"), ("b", "uid-b", "4")]
        assert "b" not in hub.objects
        assert execution.outcome is SubstepOutcome.COMPLETED
        assert execution.refusal is None

    def test_repeated_conflicts_fail_closed_after_three_attempts(self, tmp_path, no_sleep, caplog):
        race = _replace_on({1, 2, 3, 4}, lambda attempt: _rv(_mc("b"), str(3 + attempt)))

        with caplog.at_level(logging.ERROR, logger="acm_switchover"):
            hub, _decommission_, execution = self._run(tmp_path, race)

        assert [entry for entry in hub.deletes if entry[0] == "b"] == [
            ("b", "uid-b", "3"),
            ("b", "uid-b", "4"),
            ("b", "uid-b", "5"),
        ]
        assert "b" in hub.objects, "left intact"
        assert execution.outcome is SubstepOutcome.FAILED
        assert execution.refusal is None, "an ordinary per-target failure: the family continues"
        assert "c" not in hub.objects
        assert "changed between the check and the delete on each of 3 attempts" in caplog.text
        # The teardown read, then one re-read after each of the three conflicts.
        assert hub.reads.count("b") == 4

    # R6: the third conflict is read again once, only to say why, and sends no fourth DELETE.
    @staticmethod
    def _changed_twice_then(third):
        def race(hub, name, attempt):
            if name == "b" and attempt in (1, 2):
                hub.objects["b"] = _rv(_mc("b"), str(3 + attempt))
            elif name == "b" and attempt == 3:
                hub.objects["b"] = copy.deepcopy(third)

        return race

    def test_a_third_conflict_whose_re_read_has_a_new_uid_is_not_the_recorded_object(self, tmp_path, no_sleep, caplog):
        race = self._changed_twice_then(_rv(_mc("b"), "9", uid="uid-replacement"))

        with caplog.at_level(logging.ERROR, logger="acm_switchover"):
            hub, _decommission_, execution = self._run(tmp_path, race)

        assert [entry[2] for entry in hub.deletes if entry[0] == "b"] == ["3", "4", "5"]
        assert hub.objects["b"]["metadata"]["uid"] == "uid-replacement", "left intact"
        assert execution.outcome is SubstepOutcome.FAILED
        assert execution.refusal is None, "an ordinary per-target failure"
        assert "ManagedCluster b is not the object recorded for teardown" in caplog.text
        assert "changed between the check and the delete" not in caplog.text

    def test_a_third_conflict_whose_re_read_shows_true_is_refused_as_no_longer_detached(self, tmp_path, no_sleep):
        race = self._changed_twice_then(_rv(_mc("b", "True"), "9"))

        hub, _decommission_, execution = self._run(tmp_path, race)

        assert [entry[2] for entry in hub.deletes if entry[0] == "b"] == ["3", "4", "5"]
        assert "b" in hub.objects and "c" in hub.objects, "b left intact and the family stopped"
        assert execution.outcome is SubstepOutcome.FAILED
        assert execution.refusal.reason == "managed_cluster_no_longer_detached"
        assert execution.refusal.clusters == (("b", "connected_true"),)

    def test_a_conflict_whose_re_read_has_a_new_uid_is_not_the_recorded_object(self, tmp_path, no_sleep, caplog):
        race = _replace_on({1}, lambda _n: _rv(_mc("b"), "9", uid="uid-replacement"))

        with caplog.at_level(logging.ERROR, logger="acm_switchover"):
            hub, _decommission_, execution = self._run(tmp_path, race)

        assert [entry for entry in hub.deletes if entry[0] == "b"] == [("b", "uid-b", "3")]
        assert hub.objects["b"]["metadata"]["uid"] == "uid-replacement"
        assert execution.outcome is SubstepOutcome.FAILED
        assert execution.refusal is None
        assert "ManagedCluster b is not the object recorded for teardown" in caplog.text

    def _gone_after_the_conflict(self, tmp_path, *after):
        """b conflicts once; each read of b after that stores the next of ``after`` (``None`` is gone)."""
        objects = {"a": _mc("a"), "b": _mc("b"), "c": _mc("c")}
        hub = _ServerHub(_items(*objects.values()), objects, race=_replace_on({1}, lambda _n: _rv(_mc("b"), "4")))
        read = hub.get_custom_resource_strict
        pending = list(after)

        def read_after_the_conflict(group, version, plural, name, namespace=None):
            if name == "b" and any(entry[0] == "b" for entry in hub.deletes):
                stored = pending.pop(0) if len(pending) > 1 else pending[0]
                if stored is None:
                    hub.objects.pop("b", None)
                else:
                    hub.objects["b"] = copy.deepcopy(stored)
            return read(group, version, plural, name, namespace=namespace)

        hub.get_custom_resource_strict = read_after_the_conflict
        return hub, _decommission(hub, tmp_path, has_observability=False)

    def test_a_conflict_whose_re_read_finds_it_gone_is_proved_absent(self, tmp_path, no_sleep):
        hub, decommission = self._gone_after_the_conflict(tmp_path, None)

        execution = decommission.teardown_managed_clusters()

        assert [entry for entry in hub.deletes if entry[0] == "b"] == [("b", "uid-b", "3")]
        assert "b" not in hub.objects
        assert execution.outcome is SubstepOutcome.COMPLETED
        assert execution.refusal is None

    def test_a_conflict_whose_re_read_finds_it_gone_still_refuses_a_new_uid_at_the_absence_proof(
        self, tmp_path, no_sleep, caplog
    ):
        hub, decommission = self._gone_after_the_conflict(tmp_path, None, _rv(_mc("b"), "9", uid="uid-replacement"))

        with caplog.at_level(logging.ERROR, logger="acm_switchover"):
            execution = decommission.teardown_managed_clusters()

        assert [entry for entry in hub.deletes if entry[0] == "b"] == [("b", "uid-b", "3")], "no DELETE after it"
        assert hub.objects["b"]["metadata"]["uid"] == "uid-replacement", "the replacement is left intact"
        assert execution.outcome is SubstepOutcome.FAILED
        assert execution.refusal is None, "an ordinary per-target failure"
        assert "ManagedCluster b was replaced; it was left intact" in caplog.text

    def test_a_read_without_a_resource_version_is_never_deleted(self, tmp_path, no_sleep):
        objects = {"b": _mc("b")}
        del objects["b"]["metadata"]["resourceVersion"]
        hub = _ServerHub(_items(*objects.values()), objects)

        execution = _decommission(hub, tmp_path, has_observability=False).teardown_managed_clusters()

        assert hub.deletes == []
        assert execution.outcome is SubstepOutcome.FAILED


@pytest.mark.unit
class TestTheResumedAndPreviewedDelete:
    def test_a_resumed_delete_started_record_with_the_same_uid_is_refused_while_available(self, tmp_path, no_sleep):
        # L4: a durable delete_started record never stands in for the detached check.
        hub = _ServerHub(_items(_mc("a"), _mc("b")), {"a": _mc("a"), "b": _mc("b", "True")})
        decommission = _decommission(hub, tmp_path, has_observability=False)
        decommission.run_record.record_teardown_phase(
            TeardownRecord(key=_mc_key("b"), expected_uid="uid-b", phase=TeardownPhase.DELETE_STARTED)
        )

        execution = decommission.teardown_managed_clusters()

        assert [entry[0] for entry in hub.deletes] == ["a"]
        assert "b" in hub.objects
        assert execution.refusal.reason == "managed_cluster_no_longer_detached"
        assert execution.refusal.clusters == (("b", "connected_true"),)

    def test_the_dry_run_preview_judges_each_cluster_it_would_delete(self, tmp_path, no_sleep):
        # M1: the gate's LIST sees Unknown; the preview's named read sees True.
        hub = _ServerHub(_items(_mc("a"), _mc("b")), {"a": _mc("a"), "b": _mc("b", "True")})

        result = _decommission(hub, tmp_path, has_observability=False, dry_run=True).decommission(interactive=False)

        assert hub.deletes == []
        assert result.succeeded is False
        assert result.changed is False
        assert result.would_change is False
        assert result.substeps == {}
        assert result.refusal.reason == "managed_cluster_no_longer_detached"
        assert result.refusal.clusters == (("b", "connected_true"),)

    def test_the_dry_run_preview_refuses_a_cluster_read_without_a_resource_version(self, tmp_path, no_sleep):
        # R7: the execute path and the collection's check mode refuse it; so does the preview.
        unbound = _mc("b")
        del unbound["metadata"]["resourceVersion"]
        hub = _ServerHub(_items(_mc("a"), _mc("b")), {"a": _mc("a"), "b": unbound})

        with pytest.raises(SwitchoverError, match="ManagedCluster b was read without a resourceVersion"):
            _decommission(hub, tmp_path, has_observability=False, dry_run=True).decommission(interactive=False)

        assert hub.deletes == []


# --------------------------------------------------------------------- the two entry points


@pytest.mark.unit
class TestEntryPoints:
    @staticmethod
    def _integrated(**kwargs):
        return Finalization(
            secondary_client=Mock(),
            state_manager=Mock(),
            acm_version="2.12.0",
            primary_client=Mock(),
            primary_has_observability=True,
            old_hub_action="decommission",
            **kwargs,
        )

    def test_finalization_waits_then_proves_the_evidence_then_decommissions(self):
        fin = self._integrated()
        order = []
        refusal = DecommissionRefusal(
            reason="managed_clusters_not_detached", message="REFUSAL TEXT", clusters=(("a", "connected_true"),)
        )
        with (
            patch("modules.finalization.Decommission") as decommission_class,
            patch.object(fin, "_require_old_hub_evidence", side_effect=lambda: order.append("evidence")),
        ):
            instance = decommission_class.return_value
            instance.wait_for_detached_managed_clusters.side_effect = lambda: order.append("wait")
            instance.decommission.side_effect = lambda **_: order.append("decommission") or DecommissionResult(
                not_attempted=("observability", "managed_clusters", "multiclusterhub"), refusal=refusal
            )
            with pytest.raises(SwitchoverError) as excinfo:
                fin._handle_old_hub()

        assert order == ["wait", "evidence", "decommission"]
        for constructed in decommission_class.call_args_list:
            assert not any("wait" in name for name in constructed.kwargs)
        assert "Old hub decommission refused: REFUSAL TEXT" in str(excinfo.value)

    def test_a_dry_run_finalization_skips_the_pre_wait(self):
        fin = self._integrated(dry_run=True)
        with patch("modules.finalization.Decommission") as decommission_class:
            fin._wait_for_old_hub_detachment()

        decommission_class.assert_not_called()
        fin.primary.list_managed_clusters_strict.assert_not_called()

    @pytest.mark.parametrize("old_hub_action", ["secondary", "none"])
    def test_other_old_hub_actions_never_wait(self, old_hub_action):
        fin = self._integrated()
        fin.old_hub_action = old_hub_action
        with (
            patch.object(fin, "_wait_for_old_hub_detachment") as pre_wait,
            patch.object(fin, "_require_old_hub_evidence"),
            patch.object(fin, "_setup_old_hub_as_secondary"),
        ):
            fin._handle_old_hub()

        pre_wait.assert_not_called()

    def _args(self, *, dry_run):
        return argparse.Namespace(dry_run=dry_run, non_interactive=True, skip_rbac_validation=True)

    @pytest.mark.parametrize("dry_run", [False, True], ids=["execute", "dry-run"])
    def test_standalone_refuses_without_waiting_and_raises_the_reportable_refusal(self, tmp_path, no_sleep, dry_run):
        hub = _GateHub(_items(_mc("spoke-a", "True")))
        hub.namespace_exists = lambda _name: False
        state = StateManager(str(tmp_path / "state.json"))

        with pytest.raises(DecommissionRefused) as excinfo:
            acm_switchover.run_decommission(self._args(dry_run=dry_run), hub, state, logging.getLogger("t"))

        assert str(excinfo.value).startswith(f"Decommission refused on {HUB}. Nothing was deleted.")
        assert "Available=True, still connected to this hub: spoke-a" in str(excinfo.value)
        assert hub.list_calls == 1

    def test_standalone_never_runs_the_pre_wait(self, tmp_path):
        hub = Mock()
        hub.namespace_exists.return_value = False
        with patch("acm_switchover.Decommission") as decommission_class:
            decommission_class.return_value.decommission.return_value = DecommissionResult()
            acm_switchover.run_decommission(
                self._args(dry_run=False), hub, StateManager(str(tmp_path / "s.json")), logging.getLogger("t")
            )
        decommission_class.return_value.wait_for_detached_managed_clusters.assert_not_called()
        assert not any("wait" in name for name in decommission_class.call_args.kwargs)

    def test_the_refusal_reaches_the_decommission_report_with_the_hub_kept(self):
        args = SimpleNamespace(argocd_resume_only=False, verbose=False, state_file="state.json", decommission=True)
        state, logger, reporter = Mock(), Mock(), Mock()
        hooks = CliOperationHooks(
            bind_runtime_hub_identities=Mock(),
            run_argocd_resume_only=Mock(),
            execute_operation=Mock(side_effect=DecommissionRefused("REFUSAL TEXT")),
            write_python_report=Mock(),
            gitops_reporter_factory=lambda: reporter,
        )

        exit_code = run_operation_mode(
            args,
            state,
            Mock(),
            None,
            logger,
            should_bind_state=False,
            should_record_state_errors=False,
            hooks=hooks,
            exit_success=0,
            exit_failure=1,
            exit_interrupt=130,
        )

        assert exit_code == 1
        state.add_error.assert_not_called()
        hooks.write_python_report.assert_called_once_with(
            args, state, "fail", logger, refusal_message="REFUSAL TEXT", redact_identity_inputs=False
        )
        report = build_operation_report(
            "decommission",
            "fail",
            "python",
            SimpleNamespace(primary_context=CONTEXT, decommission=True),
            {},
            refusal_message="REFUSAL TEXT",
            redact_identity_inputs=False,
        )
        assert report["errors"] == ["REFUSAL TEXT"]
        assert report["summary"]["error_count"] == 1
        assert report["hubs"] == {"primary": {"context": CONTEXT}}, "a refusal report keeps the hub it names"
