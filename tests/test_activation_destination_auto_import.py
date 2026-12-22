"""#600: activation clears the destination hub's stale disable-auto-import before immediate-import.

The hub being demoted keeps ``disable-auto-import`` on its non-local ManagedClusters. When it is
the destination of the next switchover, the import controller skips a ManagedCluster that still
carries the annotation, whatever ``immediate-import`` says. Activation therefore removes it from
the destination's non-local ManagedClusters after the Restore wait and before the immediate-import
step, reads them back, and fails before immediate-import when the removal is not confirmed.

The fake destination hub extends tests.test_activation_evidence.FakeHub with ManagedCluster
annotations and records every ManagedCluster patch separately from the Restore mutations.
"""

import argparse
import copy
import logging
from unittest.mock import Mock, patch

import pytest
from kubernetes.client.rest import ApiException
from urllib3.exceptions import ProtocolError

import tests.test_activation_evidence as ev
from lib.constants import DISABLE_AUTO_IMPORT_ANNOTATION, IMMEDIATE_IMPORT_ANNOTATION, LOCAL_CLUSTER_NAME
from lib.exceptions import FatalError
from lib.run_record import HubFacts, RunRecord
from lib.strict_read import StrictReadOutcome
from lib.utils import Phase, StateManager
from lib.workflow import run_phase_flow

STEP = "clear_destination_disable_auto_import"


class AnnotatedHub(ev.FakeHub):
    """A destination hub whose ManagedClusters carry annotations and accept merge patches."""

    def __init__(self, *args, annotated=(), clusters=("cluster-a",), **kwargs):
        super().__init__(*args, **kwargs)
        self.managed_clusters = list(clusters)
        self.annotations = {name: {} for name in [*clusters, LOCAL_CLUSTER_NAME]}
        for name in annotated:
            self.annotations[name][DISABLE_AUTO_IMPORT_ANNOTATION] = ""
        # (cluster, annotation, value, restore completion journaled at the time of the patch)
        self.mc_patches = []
        self.patch_failures = {}  # cluster -> ApiException raised by its disable-auto-import patch
        self.ignore_patches = set()  # clusters whose patch is accepted but not applied
        self.mc_reads = []  # outcomes served instead of the store, one per strict read

    def _items(self):
        names = self.managed_clusters + ([LOCAL_CLUSTER_NAME] if self.local_cluster else [])
        return [
            {"metadata": {"name": name, "annotations": copy.deepcopy(self.annotations.get(name, {}))}} for name in names
        ]

    def list_managed_clusters_strict(self):
        if self.mc_reads:
            return self.mc_reads.pop(0)
        return StrictReadOutcome.from_items(self._items())

    def list_custom_resources(self, **kwargs):
        # The immediate-import step's ManagedCluster list.
        if kwargs.get("plural") == "managedclusters":
            return self._items()
        return []

    def get_configmap_advisory(self, namespace, name):
        return None  # no import-controller-config: the strategy is ImportOnly (default)

    def patch_managed_cluster(self, name, patch):
        ((key, value),) = patch["metadata"]["annotations"].items()
        journal = self.journal_probe() or {}
        completed = (journal.get("restore") or {}).get("completed_at") is not None
        self.mc_patches.append((name, key, value, completed))
        if key == DISABLE_AUTO_IMPORT_ANNOTATION and name in self.patch_failures:
            raise self.patch_failures[name]
        if self.dry_run or name in self.ignore_patches:
            return {}
        if value is None:
            self.annotations[name].pop(key, None)
        else:
            self.annotations[name][key] = value
        return {}

    def clears(self):
        return [p for p in self.mc_patches if p[1] == DISABLE_AUTO_IMPORT_ANNOTATION]

    def immediate_imports(self):
        return [p for p in self.mc_patches if p[1] == IMMEDIATE_IMPORT_ANNOTATION]


def _hub(state, kind, **kwargs):
    hub = AnnotatedHub(version="2.14.3", **kwargs)
    hub.add_backups(*ev.LEGACY_INVENTORY)
    if kind != "full_restore":
        restore = ev.passive_restore()
        hub.acm[restore["metadata"]["name"]] = restore
    hub.journal_probe = lambda: ev._journal_on_disk(state)
    hub.after_mutation = lambda fake: ev.complete(fake, ev.RESTORE_NAMES[kind], version="2.14.3", kind=kind)
    # The immediate-import step reads the destination's version from the recorded hub facts.
    RunRecord(state).record_hub_facts(HubFacts(primary_version="2.14.3", secondary_version="2.14.3"))
    return hub


def _activation(hub, state, kind):
    return ev.SecondaryActivation(
        hub,
        state,
        method="full" if kind == "full_restore" else "passive",
        activation_method="restore" if kind == "passive_restore" else "patch",
        expected_managed_cluster_names=list(hub.managed_clusters),
        enforce_expected_managed_cluster_names=True,
    )


def _activate(hub, state, kind):
    with ev._no_wait():
        return _activation(hub, state, kind).activate()


@pytest.fixture
def state(tmp_path):
    manager = StateManager(str(tmp_path / "state.json"))
    manager.flush_state()
    return manager


# -- order and the three activation kinds (restore-only runs the full_restore kind) --------------


@pytest.mark.parametrize("kind", ev.KINDS)
def test_the_clear_follows_restore_completion_and_precedes_immediate_import(state, kind):
    hub = _hub(state, kind, annotated=("cluster-a",))
    assert _activate(hub, state, kind) is True

    assert hub.clears() == [("cluster-a", DISABLE_AUTO_IMPORT_ANNOTATION, None, True)]
    first_clear = hub.mc_patches.index(hub.clears()[0])
    assert hub.immediate_imports(), "immediate-import must still be applied"
    assert all(hub.mc_patches.index(p) > first_clear for p in hub.immediate_imports())
    assert DISABLE_AUTO_IMPORT_ANNOTATION not in hub.annotations["cluster-a"]
    assert state.is_step_completed(STEP)


@pytest.mark.parametrize("kind", ev.KINDS)
def test_the_step_is_recorded_between_the_restore_wait_and_immediate_import(state, kind):
    hub = _hub(state, kind)
    assert _activate(hub, state, kind) is True
    steps = [entry["name"] for entry in state.state["completed_steps"]]
    assert (
        steps.index("wait_restore_completion") < steps.index(STEP) < steps.index("apply_immediate_import_annotations")
    )


# -- scope ---------------------------------------------------------------------------------------


def test_only_annotated_non_local_clusters_are_written(state):
    hub = _hub(state, "passive_patch", annotated=("cluster-a", LOCAL_CLUSTER_NAME), clusters=("cluster-a", "cluster-b"))
    assert _activate(hub, state, "passive_patch") is True
    assert [p[0] for p in hub.clears()] == ["cluster-a"]
    assert all(p[0] != LOCAL_CLUSTER_NAME for p in hub.mc_patches)
    assert hub.annotations[LOCAL_CLUSTER_NAME] == {DISABLE_AUTO_IMPORT_ANNOTATION: ""}


def test_a_destination_without_the_annotation_gets_no_clear_write(state):
    hub = _hub(state, "full_restore", clusters=("cluster-a", "cluster-b"))
    assert _activate(hub, state, "full_restore") is True
    assert hub.clears() == []
    assert state.is_step_completed(STEP)


# -- failure, then retry -------------------------------------------------------------------------


def _error(state):
    return state.get_errors()[-1]["error"]


def test_a_failed_patch_fails_activation_before_immediate_import_and_the_retry_clears(state):
    hub = _hub(state, "passive_patch", annotated=("cluster-a", "cluster-b"), clusters=("cluster-a", "cluster-b"))
    hub.patch_failures["cluster-b"] = ApiException(status=500, reason="InternalError")
    assert _activate(hub, state, "passive_patch") is False

    assert "cluster-b" in _error(state) and "cluster-a" not in _error(state)
    assert hub.immediate_imports() == []
    assert not state.is_step_completed(STEP)

    hub.patch_failures.clear()
    hub.mc_patches.clear()
    assert _activate(hub, state, "passive_patch") is True
    assert [p[0] for p in hub.clears()] == ["cluster-b"]
    assert hub.immediate_imports()
    assert state.is_step_completed(STEP)


def test_an_annotation_still_present_after_the_patch_fails_before_immediate_import(state):
    hub = _hub(state, "full_restore", annotated=("cluster-a",))
    hub.ignore_patches.add("cluster-a")
    assert _activate(hub, state, "full_restore") is False

    assert "still present" in _error(state) and "cluster-a" in _error(state)
    assert hub.immediate_imports() == []
    assert not state.is_step_completed(STEP)

    hub.ignore_patches.clear()
    hub.mc_patches.clear()
    assert _activate(hub, state, "full_restore") is True
    assert [p[0] for p in hub.clears()] == ["cluster-a"]
    assert hub.immediate_imports()


# A dropped connection reaches the step as the class lib.kube_client._safe_failure keeps: urllib3's.
_TRANSPORT_FAILURE = ProtocolError("Kubernetes API request failed: connection error")


def test_a_transport_failure_of_a_patch_is_a_named_failure_before_immediate_import(state):
    hub = _hub(state, "passive_patch", annotated=("cluster-a", "cluster-b"), clusters=("cluster-a", "cluster-b"))
    hub.patch_failures["cluster-a"] = _TRANSPORT_FAILURE
    assert _activate(hub, state, "passive_patch") is False

    assert "Failed to remove disable-auto-import" in _error(state)
    assert "cluster-a" in _error(state) and "cluster-b" not in _error(state)
    assert [p[0] for p in hub.clears()] == ["cluster-a", "cluster-b"], "every cluster is still attempted"
    assert hub.immediate_imports() == []
    assert not state.is_step_completed(STEP)


def test_a_transport_failure_of_a_patch_runs_the_workflow_phase_failure_callback(state):
    hub = _hub(state, "passive_patch", annotated=("cluster-a",))
    hub.patch_failures["cluster-a"] = _TRANSPORT_FAILURE
    on_phase_failure = Mock()

    def activation_handler(_args, phase_state, _primary, _secondary, _logger):
        return _activation(hub, phase_state, "passive_patch").activate()

    with ev._no_wait():
        result = run_phase_flow(
            argparse.Namespace(dry_run=False),
            state,
            None,
            hub,
            logging.getLogger("acm_switchover"),
            ((activation_handler, (Phase.INIT, Phase.ACTIVATION), Phase.ACTIVATION),),
            "switchover",
            Mock(return_value=False),
            Mock(),
            on_phase_failure,
            backup_continuity_guard=Mock(return_value=True),
        )
    assert result is False
    on_phase_failure.assert_called_once()
    assert "cluster-a" in _error(state)
    assert hub.immediate_imports() == []


def test_a_failed_read_back_after_the_patch_names_the_patched_clusters(state):
    hub = _hub(state, "passive_patch", annotated=("cluster-a", "cluster-b"), clusters=("cluster-a", "cluster-b"))
    original = hub.patch_managed_cluster

    def patch_then_fail_reads(name, patch):
        result = original(name, patch)
        if hub.clears():
            hub.mc_reads[:] = [StrictReadOutcome.error("read_failed")]
        return result

    hub.patch_managed_cluster = patch_then_fail_reads
    assert _activate(hub, state, "passive_patch") is False

    error = _error(state)
    assert "Could not read back" in error and "cluster-a, cluster-b" in error
    assert "read_failed" in error
    assert "immediate-import was not applied; a retry runs this step again." in error
    assert hub.immediate_imports() == []
    assert not state.is_step_completed(STEP)


@pytest.mark.parametrize(
    "outcome",
    [StrictReadOutcome.error("read_failed"), StrictReadOutcome.crd_absent("kind_not_served")],
    ids=["read-failed", "kind-not-served"],
)
def test_a_failed_read_back_fails_before_immediate_import(state, outcome):
    hub = _hub(state, "passive_restore", annotated=("cluster-a",))
    activation = _activation(hub, state, "passive_restore")
    with ev._no_wait():
        activation._apply_migration_mutation()
        activation._wait_for_restore_completion()
    hub.mc_reads = [StrictReadOutcome.from_items(hub._items()), outcome]
    with pytest.raises(FatalError, match="ManagedCluster"):
        activation._clear_destination_disable_auto_import()
    assert [p[0] for p in hub.clears()] == ["cluster-a"]


def test_a_failed_selection_read_writes_nothing(state):
    hub = _hub(state, "passive_patch", annotated=("cluster-a",))
    hub.mc_reads = [StrictReadOutcome.error("read_failed")]
    with pytest.raises(FatalError, match="ManagedCluster"):
        _activation(hub, state, "passive_patch")._clear_destination_disable_auto_import()
    assert hub.mc_patches == []


def test_a_nameless_managed_cluster_refuses_before_any_write(state):
    hub = _hub(state, "passive_patch", annotated=("cluster-a",))
    items = hub._items() + [{"metadata": {"annotations": {DISABLE_AUTO_IMPORT_ANNOTATION: ""}}}]
    hub.mc_reads = [StrictReadOutcome.from_items(items)]
    with pytest.raises(FatalError, match="malformed"):
        _activation(hub, state, "passive_patch")._clear_destination_disable_auto_import()
    assert hub.mc_patches == []


# -- resume with the step already recorded complete (#623) ---------------------------------------


def _interrupted_after_the_clear(state, kind, **kwargs):
    """A run that recorded the clear, then failed in the immediate-import step."""
    hub = _hub(state, kind, **kwargs)
    with patch.object(
        ev.SecondaryActivation, "_apply_immediate_import_annotations", side_effect=FatalError("interrupted")
    ):
        assert _activate(hub, state, kind) is False
    assert "interrupted" in _error(state)
    assert state.is_step_completed(STEP)
    assert hub.immediate_imports() == []
    hub.mc_patches.clear()
    return hub


@pytest.mark.parametrize("kind", ev.KINDS)
def test_a_resume_clears_an_annotation_that_came_back_before_immediate_import(state, kind):
    hub = _interrupted_after_the_clear(state, kind, annotated=("cluster-a",), clusters=("cluster-a", "cluster-b"))
    assert DISABLE_AUTO_IMPORT_ANNOTATION not in hub.annotations["cluster-a"]
    hub.annotations["cluster-a"][DISABLE_AUTO_IMPORT_ANNOTATION] = ""

    assert _activate(hub, state, kind) is True
    assert hub.mc_patches[0] == ("cluster-a", DISABLE_AUTO_IMPORT_ANNOTATION, None, True)
    assert len(hub.clears()) == 1
    assert sorted(p[0] for p in hub.immediate_imports()) == ["cluster-a", "cluster-b"]
    assert DISABLE_AUTO_IMPORT_ANNOTATION not in hub.annotations["cluster-a"]


def test_a_resume_on_a_clean_hub_costs_one_list_and_no_write(state):
    hub = _interrupted_after_the_clear(state, "full_restore", clusters=("cluster-a", "cluster-b"))
    state.mark_step_completed("apply_immediate_import_annotations")  # so that any patch is the clear's
    with patch.object(hub, "list_managed_clusters_strict", wraps=hub.list_managed_clusters_strict) as listed:
        assert _activate(hub, state, "full_restore") is True
    assert listed.call_count == 1
    assert hub.mc_patches == []


def _fail_the_patch(hub):
    hub.patch_failures["cluster-a"] = ApiException(status=500, reason="InternalError")


def _ignore_the_patch(hub):
    hub.ignore_patches.add("cluster-a")


def _fail_the_selection_read(hub):
    hub.mc_reads = [StrictReadOutcome.error("read_failed")]


@pytest.mark.parametrize(
    "break_the_clear, message",
    [
        (_fail_the_patch, "Failed to remove disable-auto-import"),
        (_ignore_the_patch, "still present"),
        (_fail_the_selection_read, "ManagedCluster inventory read failed"),
    ],
    ids=["patch-failed", "still-present", "read-failed"],
)
def test_a_failed_clear_on_resume_fails_before_immediate_import_and_the_next_retry_clears(
    state, break_the_clear, message
):
    hub = _interrupted_after_the_clear(state, "passive_patch", annotated=("cluster-a",))
    hub.annotations["cluster-a"][DISABLE_AUTO_IMPORT_ANNOTATION] = ""
    break_the_clear(hub)

    assert _activate(hub, state, "passive_patch") is False
    assert message in _error(state)
    assert hub.mc_reads == []
    assert hub.immediate_imports() == []
    assert not state.is_step_completed("apply_immediate_import_annotations")

    # The marker stays complete, so the next retry relies on the same repeated clear.
    hub.patch_failures.clear()
    hub.ignore_patches.clear()
    hub.mc_patches.clear()
    assert _activate(hub, state, "passive_patch") is True
    assert [p[0] for p in hub.clears()] == ["cluster-a"]
    assert hub.immediate_imports()


# -- previews ------------------------------------------------------------------------------------


def test_a_dry_run_resume_reports_the_returned_annotation_and_writes_nothing(state, caplog):
    hub = _interrupted_after_the_clear(state, "passive_patch", annotated=("cluster-a",))
    hub.annotations["cluster-a"][DISABLE_AUTO_IMPORT_ANNOTATION] = ""
    state.flush_state()
    before = open(state.state_file, "rb").read()

    hub.dry_run = True
    preview_state = StateManager(state.state_file, persist_state=False)  # as the CLI opens it for --dry-run
    caplog.set_level(logging.INFO, logger="acm_switchover")
    caplog.clear()
    assert _activate(hub, preview_state, "passive_patch") is True

    assert hub.clears() == []
    assert hub.annotations["cluster-a"] == {DISABLE_AUTO_IMPORT_ANNOTATION: ""}
    assert f"[DRY-RUN] Would remove {DISABLE_AUTO_IMPORT_ANNOTATION}" in caplog.text
    assert open(state.state_file, "rb").read() == before


def test_a_dry_run_reports_the_clusters_it_would_clear_and_writes_nothing(state, caplog):
    caplog.set_level(logging.INFO, logger="acm_switchover")
    hub = _hub(state, "passive_patch", annotated=("cluster-a",), dry_run=True)
    before = open(state.state_file, "rb").read()
    _activation(hub, state, "passive_patch")._clear_destination_disable_auto_import()
    assert hub.mc_patches == []
    assert "[DRY-RUN]" in caplog.text and "cluster-a" in caplog.text
    assert open(state.state_file, "rb").read() == before


# -- the #584 journal check still comes first ----------------------------------------------------


def _completed_resume(state, kind):
    """A run whose Restore mutation and completion are journaled; the clear is still owed."""
    hub = _hub(state, kind, annotated=("cluster-a",))
    activation = _activation(hub, state, kind)
    with ev._no_wait():
        activation._apply_migration_mutation()
        activation._wait_for_restore_completion()
    for step in ("verify_passive_sync", "activate_managed_clusters", "create_full_restore", "wait_restore_completion"):
        state.mark_step_completed(step)
    hub.mc_patches.clear()
    return hub


def test_a_compatible_journal_reaches_the_clear(state):
    """Control for the refusal below: the same resume, on the journaled minor, writes the clear."""
    hub = _completed_resume(state, "passive_patch")
    assert _activate(hub, state, "passive_patch") is True
    assert [p[0] for p in hub.clears()] == ["cluster-a"]


def test_an_incompatible_journal_refuses_before_the_clear(state):
    hub = _completed_resume(state, "passive_patch")
    journal = copy.deepcopy(RunRecord(state).migration_backups())
    hub.version = "2.15.1"
    assert _activate(hub, state, "passive_patch") is False
    assert "controller_lane_changed" in _error(state)
    assert hub.mc_patches == []
    assert RunRecord(state).migration_backups() == journal
