"""#341 option B: BackupSchedule collision repair through the real KubeClient.

Only the transport is fake (``ScheduleTransport`` stands in for the SDK's CustomObjectsApi and
ApiClient), so KubeClient's own behaviour is exercised: strict reads, retries, and the named
create's 409 reconciliation, which treats a re-read object matching the requested body as a
successful create. The flow vectors in tests/fixtures/backup_schedule_collision_vectors.json are
replayed here and, against a fake API server, by the collection's integration tests.
"""

import copy
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from kubernetes.client.rest import ApiException

import modules.finalization as finalization_module
from lib.exceptions import SwitchoverError
from lib.kube_client import KubeClient
from lib.utils import StateManager

FLOWS = json.loads(
    (Path(__file__).parent / "fixtures" / "backup_schedule_collision_vectors.json").read_text(encoding="utf-8")
)["flows"]
_CASES = {
    case["id"]: case
    for case in json.loads(
        (Path(__file__).parent / "fixtures" / "r4_04_migration_evidence_vectors.json").read_text(encoding="utf-8")
    )["cases"]
}
JOURNAL = _CASES["journal-cleanup-completed"]["input"]["candidate"]
NAMESPACE = finalization_module.BACKUP_NAMESPACE
NAME = "schedule-rhacm"
GROUP_VERSION = "cluster.open-cluster-management.io/v1beta1"


def vector_schedule(flow):
    """The live BackupSchedule a flow vector describes (the collection's fake-API tests build the same one)."""
    if flow["phase"] is None:
        return None
    return {
        "apiVersion": GROUP_VERSION,
        "kind": "BackupSchedule",
        "metadata": {
            "name": NAME,
            "namespace": NAMESPACE,
            "uid": "uid-bs",
            "resourceVersion": "7",
            "generation": 3,
            "creationTimestamp": "2024-01-01T00:00:00Z",
            "managedFields": [{"manager": "kubectl"}],
            "labels": {"app.kubernetes.io/managed-by": "gitops"},
            "annotations": {"example.com/owner": "platform"},
        },
        "spec": {
            "veleroSchedule": "0 */1 * * *",
            "veleroTtl": "120h",
            **({"paused": True} if flow.get("paused") else {}),
        },
        "status": flow["status"] if "status" in flow else {"phase": flow["phase"]},
    }


def _error(status):
    return ApiException(status=status, reason={403: "Forbidden", 404: "NotFound", 409: "Conflict"}.get(status, "Error"))


class ScheduleTransport:
    """A tiny destination hub: BackupSchedules, the journaled Restore locator, and the vector's faults."""

    def __init__(self, flow):
        self.faults = flow.get("faults", {})
        schedule = vector_schedule(flow)
        self.schedules = {} if schedule is None else {NAME: schedule}
        self.original = copy.deepcopy(schedule)
        self.writes = []
        self.bodies = []
        self.locator_reads = 0
        self.deleted = False
        self.posts = 0
        self.wait_read_failed = False
        self.schedule_reads_fail = False
        self.named_gets_after_delete = 0
        self.listed = False
        self.replacement_installed = None
        self._rv = 100

    def _next_rv(self):
        self._rv += 1
        return str(self._rv)

    # Python's named schedule GETs after the DELETE: the deletion wait's poll, then the re-create's
    # pre-read (2); after a failed create, the restoration's pre-read (3).
    _PRE_READ_GETS = {"recreate": 2, "restore": 3}

    def _maybe_install_replacement(self):
        """A healthy replacement, before the request that follows the write's pre-read (or the LIST)."""
        if self.replacement_installed is not None:
            return
        before_write = self.faults.get("replacement_before_write")
        due = (self.faults.get("replacement_after_list") and self.listed) or (
            before_write and self.named_gets_after_delete >= self._PRE_READ_GETS[before_write]
        )
        if not due:
            return
        replacement = copy.deepcopy(self.original)
        replacement["metadata"].update(uid="uid-replacement", resourceVersion=self._next_rv())
        replacement["metadata"].pop("deletionTimestamp", None)
        if self.faults.get("replacement") == "conflicting":
            replacement["spec"]["veleroSchedule"] = "0 */6 * * *"
            replacement["metadata"]["labels"] = {"owner": "concurrent"}
        replacement["status"] = {"phase": "Enabled"}
        self.schedules[NAME] = replacement
        self.replacement_installed = copy.deepcopy(replacement)

    # -- discovery (KubeClient._request_bytes) --
    def call_api(self, path, method, **kwargs):
        if method == "POST":  # KubeClient's one-request guarded create
            assert path == "/apis/{group}/{version}/namespaces/{namespace}/{plural}"
            assert kwargs["path_params"]["plural"] == "backupschedules"
            return SimpleNamespace(data=json.dumps(self._create(kwargs["body"])).encode())
        assert (path, method) == (f"/apis/{GROUP_VERSION}", "GET")
        resources = [
            {"name": "backupschedules", "kind": "BackupSchedule", "namespaced": True},
            {"name": "restores", "kind": "Restore", "namespaced": True},
        ]
        return SimpleNamespace(
            data=json.dumps({"kind": "APIResourceList", "groupVersion": GROUP_VERSION, "resources": resources}).encode()
        )

    def list_namespaced_custom_object(self, **kwargs):
        assert kwargs["plural"] == "backupschedules"
        if self.faults.get("inventory"):
            raise _error(self.faults["inventory"])
        self.listed = True
        return {
            "apiVersion": GROUP_VERSION,
            "kind": "BackupScheduleList",
            "metadata": {"resourceVersion": self._next_rv()},
            "items": [copy.deepcopy(item) for item in self.schedules.values()],
        }

    def get_namespaced_custom_object(self, **kwargs):
        if kwargs["plural"] == "restores":
            self.locator_reads += 1
            if self.faults.get("locator_after_delete") and self.deleted:
                raise _error(500)
            raise _error(404)
        assert kwargs["plural"] == "backupschedules"
        self._maybe_install_replacement()
        if self.deleted:
            self.named_gets_after_delete += 1
        if self.schedule_reads_fail:
            raise _error(403)
        if self.faults.get("wait_read") and self.deleted and not self.wait_read_failed:
            self.wait_read_failed = True
            raise _error(self.faults["wait_read"])
        if kwargs["name"] not in self.schedules:
            raise _error(404)
        return copy.deepcopy(self.schedules[kwargs["name"]])

    def delete_namespaced_custom_object(self, **kwargs):
        self._maybe_install_replacement()
        self.writes.append("DELETE")
        preconditions = getattr(kwargs.get("body"), "preconditions", None)
        expected = getattr(preconditions, "uid", None)
        live = self.schedules.get(kwargs["name"])
        if live is None:
            raise _error(404)
        if expected is not None and live["metadata"]["uid"] != expected:
            raise _error(409)
        self.deleted = True
        if self.faults.get("terminating_delete"):
            self.schedules[kwargs["name"]]["metadata"]["deletionTimestamp"] = "2024-01-02T00:00:00Z"
        else:
            self.schedules.pop(kwargs["name"], None)
        return {"kind": "Status", "status": "Success"}

    def create_namespaced_custom_object(self, **kwargs):
        return self._create(kwargs["body"])

    def _create(self, body):
        self._maybe_install_replacement()
        name = body["metadata"]["name"]
        self.writes.append("POST")
        self.bodies.append(copy.deepcopy(body))
        self.posts += 1
        create = self.faults.get("create")
        if create == "all" or (create == "first" and self.posts == 1):
            raise self.faults.get("create_error") or _error(403)
        conflict = self.faults.get("create_conflict")
        if conflict and self.posts == 1:
            if conflict == "replacement":
                replacement = copy.deepcopy(self.original)
                replacement["metadata"].update(uid="uid-replacement", resourceVersion=self._next_rv())
                replacement["spec"]["veleroSchedule"] = "0 */6 * * *"
                replacement["status"] = {"phase": "Enabled"}
                self.schedules[name] = replacement
            elif conflict == "terminating":
                original = copy.deepcopy(self.original)
                original["metadata"]["deletionTimestamp"] = "2024-01-02T00:00:00Z"
                self.schedules[name] = original
            elif conflict == "unreadable":
                self.schedule_reads_fail = True
            raise _error(409)
        if name in self.schedules:
            raise _error(409)
        created = copy.deepcopy(body)
        created["metadata"].update(uid=f"uid-{name}-recreated", resourceVersion=self._next_rv())
        self.schedules[name] = created
        return copy.deepcopy(created)


def _client(transport):
    client = object.__new__(KubeClient)
    client.context = "fake-secondary"
    client.dry_run = False
    client.request_timeout = 1
    client.disable_hostname_verification = False
    client.custom_api = transport
    client._api_client = transport
    client.core_v1 = transport
    return client


def replay(flow, tmp_path, transport=None):
    """Run the Python repair step against one flow vector; return (transport, error message or None)."""
    transport = transport or ScheduleTransport(flow)
    state = StateManager(str(tmp_path / "state.json"))
    state.state["config"]["migration_backups"] = copy.deepcopy(JOURNAL)
    state.flush_state()
    with patch("modules.finalization.BackupScheduleManager"):
        fin = finalization_module.Finalization(
            secondary_client=_client(transport), state_manager=state, acm_version="2.14.0"
        )
    fin._cleanup_journal = copy.deepcopy(JOURNAL)
    error = None
    with patch("modules.finalization.time.sleep"), patch("lib.waiter.time.sleep"):
        try:
            fin._fix_backup_schedule_collision()
        except SwitchoverError as exc:
            error = str(exc)
    return transport, error


@pytest.mark.unit
@pytest.mark.parametrize("flow", FLOWS, ids=lambda flow: flow["id"])
def test_collision_repair_flow_vectors(flow, tmp_path):
    transport, error = replay(flow, tmp_path)

    assert transport.writes == flow["writes"]
    if flow.get("replacement_preserved"):
        assert transport.replacement_installed is not None
        assert transport.schedules[NAME] == transport.replacement_installed
    if flow["outcome"] == "pass":
        assert error is None
    else:
        assert error is not None
        for fragment in flow["fragments"]:
            assert fragment in error
        for fragment in flow.get("absent", []):
            assert fragment not in error


def _flow(flow_id):
    return next(flow for flow in FLOWS if flow["id"] == flow_id)


@pytest.mark.unit
def test_a_healthy_schedule_is_neither_read_by_name_nor_proved_nor_written(tmp_path):
    transport, error = replay(_flow("healthy"), tmp_path)

    assert (transport.writes, error, transport.locator_reads) == ([], None, 0)


@pytest.mark.unit
def test_the_recreate_keeps_labels_and_annotations_without_server_managed_metadata(tmp_path):
    transport, error = replay(_flow("collision"), tmp_path)

    assert error is None
    assert transport.bodies == [
        {
            "apiVersion": GROUP_VERSION,
            "kind": "BackupSchedule",
            "metadata": {
                "name": NAME,
                "namespace": NAMESPACE,
                "labels": {"app.kubernetes.io/managed-by": "gitops"},
                "annotations": {"example.com/owner": "platform"},
            },
            "spec": {"veleroSchedule": "0 */1 * * *", "veleroTtl": "120h"},
        }
    ]
    assert transport.schedules[NAME]["metadata"]["uid"] == "uid-schedule-rhacm-recreated"


@pytest.mark.unit
def test_a_failed_recreate_restores_the_saved_body_only_after_a_fresh_locator_proof(tmp_path):
    transport, error = replay(_flow("create-fails-restore-succeeds"), tmp_path)

    assert transport.writes == ["DELETE", "POST", "POST"]
    assert transport.bodies[0] == transport.bodies[1]
    assert transport.locator_reads == 2  # before the DELETE, and again before the restoration
    assert "uid-schedule-rhacm-recreated" in error


@pytest.mark.unit
def test_a_terminating_original_returned_by_the_409_reconciliation_is_never_success(tmp_path):
    """Astra 9e85083b H1: KubeClient answers a 409 whose re-read matches the body with the existing
    object. The deleted original, still terminating, matches; it is not a re-created schedule."""
    transport, error = replay(_flow("recreate-conflict-terminating-original"), tmp_path)

    assert transport.writes == ["DELETE", "POST"]
    assert "uid-bs" in error and "being deleted" in error
    assert "was restored" not in error
    assert transport.schedules[NAME]["metadata"]["deletionTimestamp"]


@pytest.mark.unit
def test_a_failed_locator_proof_after_a_failed_recreate_never_restores_blindly(tmp_path):
    transport, error = replay(_flow("create-fails-locator-proof-fails"), tmp_path)

    assert transport.writes == ["DELETE", "POST"]
    assert "unreadable is never absent" in error
    assert '"veleroSchedule": "0 */1 * * *"' in error


@pytest.mark.unit
def test_repair_failure_messages_carry_no_raw_api_response(tmp_path):
    canary = "RAW-RESPONSE-CANARY"
    refused = ApiException(status=403, reason="Forbidden")
    refused.body = '{"message":"%s"}' % canary
    refused.headers = {"X-Canary": canary}
    flow = copy.deepcopy(_flow("restore-fails"))
    flow["faults"]["create_error"] = refused

    transport, error = replay(flow, tmp_path)

    assert transport.writes == ["DELETE", "POST", "POST"]
    assert canary not in error
    assert "did not complete verifiably" in error


@pytest.mark.unit
def test_a_refused_delete_restores_nothing_over_the_schedule_still_present(tmp_path):
    flow = _flow("collision")
    transport = ScheduleTransport(flow)

    def refuse(**kwargs):
        transport.writes.append("DELETE")
        raise _error(403)

    transport.delete_namespaced_custom_object = refuse

    transport, error = replay(flow, tmp_path, transport)

    assert transport.writes == ["DELETE"]
    assert "uid-bs" in error and "was not overwritten" in error
    assert "may have no BackupSchedule" in error
    assert transport.locator_reads == 2


@pytest.mark.unit
def test_a_replacement_seen_by_the_deletion_wait_is_never_restored_over(tmp_path):
    flow = _flow("collision")
    transport = ScheduleTransport(flow)
    plain_delete = transport.delete_namespaced_custom_object

    def delete_then_replace(**kwargs):
        plain_delete(**kwargs)
        replacement = copy.deepcopy(transport.original)
        replacement["metadata"]["uid"] = "uid-replacement"
        transport.schedules[NAME] = replacement

    transport.delete_namespaced_custom_object = delete_then_replace

    transport, error = replay(flow, tmp_path, transport)

    assert transport.writes == ["DELETE"]
    assert "reappeared with a different uid" in error
    assert "uid-replacement" in error and "was not overwritten" in error
    assert transport.schedules[NAME]["metadata"]["uid"] == "uid-replacement"


@pytest.mark.unit
def test_a_read_back_with_another_spec_is_never_success(tmp_path):
    """A 2xx create proves nothing about a different object read back at the name: the read-back
    must carry the saved spec (the collection's kubernetes.core create can return over a 409)."""
    flow = _flow("collision")
    transport = ScheduleTransport(flow)
    plain_create = transport._create

    def create_then_replace(body):
        created = plain_create(body)
        transport.schedules[NAME]["spec"]["veleroSchedule"] = "0 */6 * * *"
        return created

    transport._create = create_then_replace

    transport, error = replay(flow, tmp_path, transport)

    assert transport.writes == ["DELETE", "POST"]
    assert "is not proven re-created (uid uid-schedule-rhacm-recreated, spec differs)" in error
    assert "was not overwritten" in error and "may have no BackupSchedule" in error


@pytest.mark.unit
def test_the_guarded_create_serves_only_restores_and_backup_schedules(tmp_path):
    from lib.validation import ValidationError

    client = _client(ScheduleTransport(_flow("collision")))
    with pytest.raises(ValidationError, match="only restores and backupschedules"):
        client.create_custom_resource_guarded(
            {"metadata": {"name": "x"}}, plural="managedclusters", namespace=NAMESPACE
        )


@pytest.mark.unit
@pytest.mark.parametrize(
    "flow_id,planned",
    [
        ("collision", "Would delete and re-create BackupSchedule schedule-rhacm (it reports BackupCollision)"),
        ("healthy", "No BackupSchedule collision repair planned: schedule-rhacm does not report BackupCollision"),
    ],
)
def test_a_dry_run_reports_the_planned_repair_and_writes_nothing(tmp_path, caplog, flow_id, planned):
    """The collection's preview (dry-run, validate, or check mode) publishes the same plan."""
    transport = ScheduleTransport(_flow(flow_id))
    client = _client(transport)
    client.dry_run = True
    state = StateManager(str(tmp_path / "state.json"))
    with patch("modules.finalization.BackupScheduleManager"):
        fin = finalization_module.Finalization(
            secondary_client=client, state_manager=state, acm_version="2.14.0", dry_run=True
        )

    with caplog.at_level("INFO", logger="acm_switchover"):
        fin._fix_backup_schedule_collision()

    assert planned in caplog.text
    assert transport.writes == []
    assert transport.locator_reads == 0


@pytest.mark.unit
def test_a_replacement_installed_at_the_delete_itself_is_refused_by_the_uid_precondition(tmp_path):
    """The pre-delete read narrows the window; the UID precondition closes it. Nothing is deleted,
    nothing is restored, and the refusal carries no stranded-hub warning."""
    flow = _flow("collision")
    transport = ScheduleTransport(flow)
    plain_delete = transport.delete_namespaced_custom_object

    def replace_then_delete(**kwargs):
        replacement = copy.deepcopy(transport.original)
        replacement["metadata"]["uid"] = "uid-replacement"
        transport.schedules[NAME] = replacement
        transport.replacement_installed = copy.deepcopy(replacement)
        return plain_delete(**kwargs)

    transport.delete_namespaced_custom_object = replace_then_delete

    transport, error = replay(flow, tmp_path, transport)

    assert transport.writes == ["DELETE"]
    assert transport.schedules[NAME] == transport.replacement_installed
    assert "was not deleted" in error and "was left intact" in error
    assert "may have no BackupSchedule" not in error
    assert transport.locator_reads == 1
