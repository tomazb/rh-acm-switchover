"""One fake hub and one scenario table for finalization's Restore writes (#611), both form factors.

Finalization deletes switchover Restores on the promoted hub and replaces the old hub's passive
sync Restore. Each scenario changes a Restore between two requests and states what must be left.
The Python CLI (tests/test_finalization_restore_identity.py, a real KubeClient) and the collection
(test_finalization_restore_identity_runtime.py, the shipped tasks) run the same scenarios against
the same HTTP server, so neither can pass on a behaviour the other lacks.

The Restore API here answers as a real API server does, unlike the stricter base fake: a DELETE
without preconditions is accepted, a merge PATCH is applied, and a DELETE honours exactly the
preconditions it carries; with dryRun=All a write is answered and not stored. Every Restore
request is recorded with its body and its reply.
"""

from __future__ import annotations

import copy
import socket
from dataclasses import dataclass, field
from typing import Any, Callable
from urllib.parse import parse_qs, urlsplit

from ansible_collections.tomazb.acm_switchover.tests.integration.migration_fake_api import (
    ACM_GV,
    NS,
    PASSIVE,
    FakeMigrationHub,
    _merge,
)

FULL = "restore-acm-full"
CUSTOM = "nightly-passive-sync"
OLD_HUB_SPEC = {
    "syncRestoreWithNewBackups": True,
    "restoreSyncInterval": "10m",
    "cleanupBeforeRestore": "CleanupRestored",
    "veleroManagedClustersBackupName": "skip",
    "veleroCredentialsBackupName": "latest",
    "veleroResourcesBackupName": "latest",
}
_RESTORES_PATH = f"/apis/{ACM_GV}/namespaces/{NS}/restores"


def restore(name: str, *, uid: str | None = None, rv: str = "11", sync: bool = True, **spec) -> dict:
    return {
        "apiVersion": ACM_GV,
        "kind": "Restore",
        "metadata": {"name": name, "namespace": NS, "uid": uid or f"uid-read-{name}", "resourceVersion": rv},
        "spec": {
            "syncRestoreWithNewBackups": sync,
            "veleroManagedClustersBackupName": "latest",
            "veleroCredentialsBackupName": "latest",
            "veleroResourcesBackupName": "latest",
            "cleanupBeforeRestore": "None",
            **spec,
        },
        "status": {"phase": "Enabled"},
    }


class RestoreIdentityHub(FakeMigrationHub):
    """A hub whose Restores can change between any two requests, with every reply recorded."""

    def __init__(self, restores: list[dict] | None = None, *, cluster_uid: str = "uid-secondary"):
        # Called under the lock before each Restore request is answered, with that request's
        # method, its Restore name (None for a LIST) and the number of earlier such requests.
        self.before: Callable[["RestoreIdentityHub", str, str | None, int], object] | None = None
        self.snapshots: dict[str, dict] = {}
        # An accepted DELETE only marks these Restores terminating; each is gone after so many reads.
        self.finalizer_reads: dict[str, int] = {}
        # While set, a DELETE is never answered: "applied" performs it first, "lost" does not.
        self.unanswered_delete: str | None = None
        # With this set, only the first DELETE stays unanswered: a second one would be answered.
        self.unanswered_delete_once = False
        self.unanswered_create: str | None = None
        # Called with every Restore read's name (None for a LIST) and its reply, which it may distort.
        self.reply: Callable[["RestoreIdentityHub", str | None, dict], object] | None = None
        # Called like `before`; a (status, location) answers the request with that redirect instead.
        self.redirect: Callable[["RestoreIdentityHub", str, str | None], tuple[int, str] | None] | None = None
        self.trace: list[dict] = []
        super().__init__(cluster_uid=cluster_uid, restores=restores or [])

    # -- what a scenario does to the hub ------------------------------------------------------

    def replace(self, name: str, **changes) -> None:
        """Another client deleted the Restore and created a new one at its name."""
        self.acm[name] = restore(name, uid=f"uid-other-{name}", rv=self.next_rv(), **changes)

    def touch_status(self, name: str) -> None:
        """The controller updated the status: the same object at a new resourceVersion."""
        self.acm[name]["status"] = {"phase": "Running", "lastMessage": f"pass {self.next_rv()}"}
        self.acm[name]["metadata"]["resourceVersion"] = self.next_rv()

    def reconcile(self, name: str) -> None:
        """The controller's first reconcile: its finalizer Update writes the whole object back.

        cluster-backup-operator addResourcesFinalizer does a full Update, and metav1.Duration
        marshals 10m as 10m0s, so the stored interval changes its spelling; empty optional
        structs (hooks) appear as well.
        """
        current = self.acm[name]
        current["metadata"]["finalizers"] = ["restores.cluster.open-cluster-management.io/finalizer"]
        current["metadata"]["resourceVersion"] = self.next_rv()
        current["spec"].update(restoreSyncInterval="10m0s", hooks={})

    # -- what the scenario observed -----------------------------------------------------------

    def restore_writes(self) -> list[tuple[str, str, int | None]]:
        return [(t["method"], t["name"], t["status"]) for t in self.trace if t["method"] != "GET"]

    def deletes(self) -> list[dict]:
        return [t for t in self.trace if t["method"] == "DELETE"]

    def deleted(self) -> bool:
        return any(t["status"] == 200 for t in self.deletes())

    def explain(self) -> str:
        return "\n".join(str(entry) for entry in self.trace)

    # -- the Restore API ----------------------------------------------------------------------

    def _advance_termination(self, name: str) -> None:
        if name in self.acm and self.acm[name]["metadata"].get("deletionTimestamp"):
            if self.finalizer_reads.get(name, 0) <= 0:
                del self.acm[name]
            else:
                self.finalizer_reads[name] -= 1

    def _delete(self, name: str, body: Any) -> tuple[dict | None, int]:
        if name not in self.acm:
            return None, 404
        current = self.acm[name]
        expected = ((body or {}).get("preconditions") or {}) if isinstance(body, dict) else {}
        for key in ("uid", "resourceVersion"):
            if expected.get(key) is not None and expected[key] != current["metadata"].get(key):
                return None, 409
        if self.finalizer_reads.get(name):
            current["metadata"]["deletionTimestamp"] = "2024-01-03T00:00:00Z"
            current["metadata"]["resourceVersion"] = self.next_rv()
            return copy.deepcopy(current), 200
        del self.acm[name]
        return {"apiVersion": "v1", "kind": "Status", "status": "Success"}, 200

    def _answer(self, method: str, name: str | None, body: Any) -> tuple[dict | None, int]:
        if method == "GET":
            for known in [name] if name else list(self.acm):
                self._advance_termination(known)
            if name is None:
                return {
                    "apiVersion": ACM_GV,
                    "kind": "RestoreList",
                    "metadata": {"resourceVersion": self.next_rv()},
                    "items": copy.deepcopy(list(self.acm.values())),
                }, 200
            return (copy.deepcopy(self.acm[name]), 200) if name in self.acm else (None, 404)
        if method == "DELETE":
            return self._delete(name or "", body)
        if method == "PATCH":
            if name not in self.acm:
                return None, 404
            _merge(self.acm[name], body or {})
            self.acm[name]["metadata"]["resourceVersion"] = self.next_rv()
            return copy.deepcopy(self.acm[name]), 200
        created = copy.deepcopy(body)
        created_name = created["metadata"]["name"]
        if created_name in self.acm:
            return None, 409
        created["metadata"].update(
            uid=f"uid-created-{created_name}-{self.next_rv()}", resourceVersion=self.next_rv(), generation=1
        )
        self.acm[created_name] = created
        return copy.deepcopy(created), 201

    def _handler(self):
        hub = self
        base: Any = super()._handler()

        class Handler(base):
            def _restore_request(self, method: str) -> bool:
                path = self._path()
                if path != _RESTORES_PATH and not path.startswith(_RESTORES_PATH + "/"):
                    return False
                hub._record(method, path)
                body = self._body() if method != "GET" else None
                with hub._lock:
                    name = path[len(_RESTORES_PATH) + 1 :] or None
                    target = name or ((body or {}).get("metadata") or {}).get("name")
                    seen = sum(1 for t in hub.trace if (t["method"], t["name"]) == (method, target))
                    if hub.before is not None:
                        hub.before(hub, method, target, seen)
                    live = (hub.acm.get(target) or {}).get("metadata") or {}
                    entry = {
                        "method": method,
                        "name": target,
                        "body": body,
                        "query": urlsplit(self.path).query,
                        "live": (live.get("uid"), live.get("resourceVersion")),
                        "status": None,
                    }
                    hub.trace.append(entry)
                    redirect = hub.redirect(hub, method, target) if hub.redirect is not None else None
                    if redirect is not None:
                        entry["status"], location = redirect
                        self.send_response(entry["status"])
                        self.send_header("Location", location)
                        self.send_header("Content-Length", "0")
                        self.end_headers()
                        return True
                    failure = hub._failure(method, path)
                    if failure is not None:
                        entry["status"] = failure
                        self._status(failure, "InternalError")
                        return True
                    unanswered = {"DELETE": hub.unanswered_delete, "POST": hub.unanswered_create}.get(method)
                    if unanswered != "lost":
                        stored = copy.deepcopy(hub.acm)
                        payload, status = hub._answer(method, name, body)
                        if parse_qs(entry["query"]).get("dryRun") == ["All"]:
                            hub.acm = stored
                    if method == "GET" and payload is not None and hub.reply is not None:
                        hub.reply(hub, name, payload)
                    if unanswered:
                        if method == "DELETE" and hub.unanswered_delete_once:
                            hub.unanswered_delete = None
                        # No reply at all: the client cannot know what happened to its request.
                        self.close_connection = True
                        self.connection.shutdown(socket.SHUT_RDWR)
                        return True
                    entry["status"] = status
                if payload is None:
                    self._status(status, {404: "NotFound", 409: "Conflict"}[status])
                else:
                    self._json(payload, status=status)
                return True

            def do_GET(self):
                return self._restore_request("GET") or super().do_GET()

            def do_DELETE(self):
                return self._restore_request("DELETE") or super().do_DELETE()

            def do_PATCH(self):
                return self._restore_request("PATCH") or super().do_PATCH()

            def do_POST(self):
                return self._restore_request("POST") or super().do_POST()

        return Handler


@dataclass(frozen=True)
class Case:
    """One scenario: the Restores a hub starts with, what changes when, and what must be true after."""

    id: str
    number: int  # the numbered case of issue #611's test list
    restores: tuple[dict, ...]
    arrange: Callable[[RestoreIdentityHub], object] = lambda hub: None
    fails: bool = False
    says: tuple[str, ...] = ()
    # (method, name, reply status) of every Restore write, in order; None is an unanswered request.
    writes: tuple[tuple[str, str, int | None], ...] = ()
    # UIDs the hub must still hold afterwards, by name; a name not listed must be gone.
    left: dict[str, str] = field(default_factory=dict)
    # Names whose object must be exactly as the scenario's last change left it.
    untouched: tuple[str, ...] = ()


def snapshot(hub: RestoreIdentityHub, name: str) -> None:
    """Remember an object as another client left it, to prove later that nothing changed it."""
    hub.snapshots[name] = copy.deepcopy(hub.acm[name])


def on(method: str, name: str, action: Callable[[RestoreIdentityHub], object], *, nth: int = 0):
    """Run `action` immediately before the nth request of this kind is answered."""

    def arrange(hub: RestoreIdentityHub) -> None:
        def before(_hub, seen_method, seen_name, seen):
            if (seen_method, seen_name, seen) == (method, name, nth):
                action(_hub)

        hub.before = before

    return arrange


def _replace_and_remember(name: str, **changes):
    def action(hub: RestoreIdentityHub) -> None:
        hub.replace(name, **changes)
        snapshot(hub, name)

    return action


def _terminate_then_replace(name: str):
    """The accepted DELETE leaves the object terminating; before a later read another UID holds the name."""

    def arrange(hub: RestoreIdentityHub) -> None:
        hub.finalizer_reads[name] = 50
        reads = {"after_delete": 0}

        def before(_hub, method, seen_name, _seen):
            deleted = any(t["method"] == "DELETE" and t["name"] == name for t in _hub.trace)
            if method == "GET" and seen_name in (name, None) and deleted:
                reads["after_delete"] += 1
                if reads["after_delete"] == 2:
                    _hub.finalizer_reads.pop(name)
                    _replace_and_remember(name)(_hub)

        hub.before = before

    return arrange


def _linger(name: str, reads: int = 1):
    """The accepted DELETE leaves the object terminating for some reads, as a finalizer does."""

    def arrange(hub: RestoreIdentityHub) -> None:
        hub.finalizer_reads[name] = reads

    return arrange


def _change_before_every_delete(name: str):
    def arrange(hub: RestoreIdentityHub) -> None:
        def before(_hub, method, seen_name, _seen):
            if (method, seen_name) == ("DELETE", name):
                _hub.touch_status(name)

        hub.before = before

    return arrange


def _unanswered(kind: str, *, once: bool = False):
    def arrange(hub: RestoreIdentityHub) -> None:
        hub.unanswered_delete = kind
        hub.unanswered_delete_once = once

    return arrange


def _turn_sync_off(hub: RestoreIdentityHub) -> None:
    hub.acm[CUSTOM]["spec"]["syncRestoreWithNewBackups"] = False
    hub.acm[CUSTOM]["metadata"]["resourceVersion"] = hub.next_rv()
    snapshot(hub, CUSTOM)


def _redirected(method: str, status: int, *arrangements, frm: str, to: str | None = None, when=lambda hub: True):
    """The first such request for `frm` (or for the list) is answered with a redirect to `to`, or to itself."""

    def arrange(hub: RestoreIdentityHub) -> None:
        for other in arrangements:
            other(hub)

        def redirect(_hub, seen_method, seen_name):
            if seen_method != method or seen_name not in (frm, None) or not when(_hub):
                return None
            _hub.redirect = None
            own = "" if method == "POST" or seen_name is None else f"/{seen_name}"
            return status, _RESTORES_PATH + (f"/{to}" if to else own)

        hub.redirect = redirect

    return arrange


def _misreport(when: Callable[[RestoreIdentityHub], object], *arrangements, **changes):
    """While `when` holds, every read reports its Restores with these metadata values, kind or apiVersion."""

    def arrange(hub: RestoreIdentityHub) -> None:
        for other in arrangements:
            other(hub)

        def reply(_hub, name, payload):
            if when(_hub):
                for item in [payload] if name else payload["items"]:
                    for key, value in changes.items():
                        (item if key in ("kind", "apiVersion") else item["metadata"])[key] = value

        hub.reply = reply

    return arrange


def _list_of_another_type(when, *arrangements, second_page: bool = False, empty: bool = False, **types):
    """While `when` holds, the list calls itself a list of another kind or apiVersion.

    With `second_page` only its last page does, which has no rows; `empty` leaves out the rows of every page.
    """

    def arrange(hub: RestoreIdentityHub) -> None:
        for other in arrangements:
            other(hub)

        def reply(_hub, name, payload):
            if name is not None or not when(_hub):
                return
            last = not second_page or "continue" in parse_qs(_hub.trace[-1]["query"])
            if empty or (second_page and last):
                payload["items"] = []
            if second_page:
                payload["metadata"] = {"resourceVersion": "7", **({} if last else {"continue": "next"})}
            if last:
                payload.update(types)

        hub.reply = reply

    return arrange


def _conflicted(hub: RestoreIdentityHub) -> bool:
    return any(t["status"] == 409 for t in hub.deletes())


# A reply that names another object, or none: never the Restore that was asked for.
_WRONG_IDENTITY: tuple[tuple[str, dict], ...] = (
    ("another-name", {"name": "another-restore"}),
    ("another-namespace", {"namespace": "default"}),
    ("another-kind", {"kind": "BackupSchedule"}),
    ("another-apiVersion", {"apiVersion": "velero.io/v1"}),
)
# The same for the list that the rows came in, on its first page and on a later one.
_WRONG_LIST: tuple[tuple[str, dict], ...] = (
    ("of-another-kind", {"kind": "BackupScheduleList"}),
    ("of-another-apiVersion", {"apiVersion": "velero.io/v1"}),
    ("with-a-second-page-of-another-kind", {"kind": "BackupScheduleList", "second_page": True}),
)
_UNREADABLE = "unreadable is never absent"
_REPLACED = "was replaced after it was read"
_RERUN = "rerun finalization"


def delete_cases(name: str) -> tuple[Case, ...]:
    """The cases both delete steps share: generic cleanup of `name`, and the old hub's `name`."""
    read = restore(name)
    other = f"uid-other-{name}"
    same = f"uid-read-{name}"
    return (
        Case(
            "replaced-before-delete",
            1,
            (read,),
            on("DELETE", name, _replace_and_remember(name)),
            fails=True,
            says=(name, _REPLACED, "was not deleted", _RERUN),
            writes=(("DELETE", name, 409),),
            left={name: other},
            untouched=(name,),
        ),
        Case(
            "changes-before-every-delete",
            4,
            (read,),
            _change_before_every_delete(name),
            fails=True,
            says=(name, "4 guarded DELETE attempts", _RERUN),
            writes=(("DELETE", name, 409),) * 4,
            left={name: same},
        ),
        Case(
            "replaced-during-wait",
            6,
            (read,),
            _terminate_then_replace(name),
            fails=True,
            says=(name, _REPLACED, "was not deleted", _RERUN),
            writes=(("DELETE", name, 200),),
            left={name: other},
            untouched=(name,),
        ),
        *(
            Case(
                f"delete-unanswered-{kind}{'-once' if once else ''}",
                7,
                (read,),
                _unanswered(kind, once=once),
                fails=True,
                says=(name, "was not confirmed", _RERUN),
                writes=(("DELETE", name, None),),
                left={} if kind == "applied" else {name: same},
            )
            for kind in ("applied", "lost")
            for once in (False, True)
        ),
        *(
            Case(
                f"read-after-conflict-reports-{what}",
                4,
                (read,),
                _misreport(_conflicted, on("DELETE", name, lambda hub: hub.touch_status(name)), **metadata),
                fails=True,
                says=(name, "could not be read", _UNREADABLE),
                writes=(("DELETE", name, 409),),
                left={name: same},
            )
            for what, metadata in _WRONG_IDENTITY
        ),
        # A redirect is no answer from the Restore: nothing may be sent or concluded after it.
        *(
            Case(
                f"delete-redirected-{what}",
                7,
                (read,),
                _redirected("DELETE", status, frm=name, to=to),
                fails=True,
                says=(name, "was not confirmed", _RERUN),
                writes=(("DELETE", name, status),),
                left={name: same},
            )
            for what, status, to in (("to-itself", 307, None), ("to-a-missing-name", 303, "another-restore"))
        ),
        Case(
            "read-after-conflict-redirected",
            4,
            (read,),
            _redirected(
                "GET",
                307,
                on("DELETE", name, lambda hub: hub.touch_status(name)),
                frm=name,
                to="another-restore",
                when=_conflicted,
            ),
            fails=True,
            says=(name, "could not be read", _UNREADABLE),
            writes=(("DELETE", name, 409),),
            left={name: same},
        ),
        Case(
            "wait-read-redirected",
            6,
            (read,),
            _redirected(
                "GET",
                307,
                _linger(name, reads=2),
                frm=name,
                to="another-restore",
                when=RestoreIdentityHub.deleted,
            ),
            fails=True,
            says=(name, _UNREADABLE),
            writes=(("DELETE", name, 200),),
            left={name: same},
        ),
        # The deleted UID is still there, under a name it cannot have moved to.
        Case(
            "wait-read-shows-the-uid-under-another-name",
            6,
            (read,),
            _misreport(RestoreIdentityHub.deleted, _linger(name, reads=2), name="another-restore"),
            fails=True,
            says=(name, _UNREADABLE),
            writes=(("DELETE", name, 200),),
            left={name: same},
        ),
        *(
            # The Restore is still terminating when a wait read reports it without its identity.
            Case(
                f"wait-read-without-{key}",
                6,
                (read,),
                _misreport(RestoreIdentityHub.deleted, _linger(name, reads=2), **{key: None}),
                fails=True,
                says=(name, _UNREADABLE),
                writes=(("DELETE", name, 200),),
                left={name: same},
            )
            for key in ("name", "uid", "resourceVersion")
        ),
    )


# Collection only: it waits on lists, Python on named reads. The Restore is still terminating
# when a list without rows, which is not a list of Restores, seems to show that it is gone.
WAIT_LIST_CASES: tuple[Case, ...] = tuple(
    Case(
        f"wait-list-{what}",
        6,
        (restore(PASSIVE),),
        _list_of_another_type(RestoreIdentityHub.deleted, _linger(PASSIVE, reads=5), empty=True, **page),
        fails=True,
        says=(PASSIVE, _UNREADABLE),
        writes=(("DELETE", PASSIVE, 200),),
        left={PASSIVE: f"uid-read-{PASSIVE}"},
    )
    for what, page in _WRONG_LIST
)


GENERIC_CASES: tuple[Case, ...] = (
    *delete_cases(PASSIVE),
    Case(
        "status-change-before-delete",
        2,
        (restore(PASSIVE),),
        on("DELETE", PASSIVE, lambda hub: hub.touch_status(PASSIVE)),
        writes=(("DELETE", PASSIVE, 409), ("DELETE", PASSIVE, 200)),
    ),
    Case("lingers-after-delete", 6, (restore(PASSIVE),), _linger(PASSIVE), writes=(("DELETE", PASSIVE, 200),)),
    Case(
        "sync-flag-turned-off",
        3,
        (restore(CUSTOM),),
        on("DELETE", CUSTOM, _turn_sync_off),
        fails=True,
        says=("Found unexpected Restore resource(s) blocking BackupSchedule enablement", CUSTOM),
        writes=(("DELETE", CUSTOM, 409),),
        left={CUSTOM: f"uid-read-{CUSTOM}"},
        untouched=(CUSTOM,),
    ),
    Case(
        "gone-before-delete",
        5,
        (restore(PASSIVE), restore(CUSTOM)),
        on("DELETE", PASSIVE, lambda hub: hub.acm.pop(PASSIVE)),
        writes=(("DELETE", PASSIVE, 404), ("DELETE", CUSTOM, 200)),
    ),
    Case(
        "a-failed-delete-does-not-hide-the-others",
        1,
        (restore(PASSIVE), restore(CUSTOM)),
        on("DELETE", PASSIVE, _replace_and_remember(PASSIVE)),
        fails=True,
        says=(PASSIVE, _REPLACED),
        writes=(("DELETE", PASSIVE, 409), ("DELETE", CUSTOM, 200)),
        left={PASSIVE: f"uid-other-{PASSIVE}"},
        untouched=(PASSIVE,),
    ),
    Case(
        "one-unexpected-restore-refuses-before-any-delete",
        3,
        (restore(PASSIVE), restore("manual-restore", sync=False)),
        fails=True,
        says=("Found unexpected Restore resource(s) blocking BackupSchedule enablement", "manual-restore"),
        left={PASSIVE: f"uid-read-{PASSIVE}", "manual-restore": "uid-read-manual-restore"},
    ),
)


def _without(key: str, name: str = PASSIVE) -> dict:
    item = restore(name)
    del item["metadata"][key]
    return item


IDENTITY_CASES: tuple[Case, ...] = tuple(
    Case(
        f"no-{key}",
        0,  # a malformed read, not one of the numbered cases
        (restore(CUSTOM), _without(key)),
        fails=True,
        says=(PASSIVE, "metadata.uid or metadata.resourceVersion"),
        left={CUSTOM: f"uid-read-{CUSTOM}", PASSIVE: f"uid-read-{PASSIVE}" if key != "uid" else ""},
    )
    for key in ("uid", "resourceVersion")
)


def _list_twice(hub: RestoreIdentityHub) -> None:
    """The inventory holds one name twice, under two UIDs; only the last one is really there."""

    def reply(_hub, name, payload):
        if name is None:
            twin = copy.deepcopy(payload["items"][-1])
            twin["metadata"]["uid"] = "uid-twin"
            payload["items"].insert(0, twin)

    hub.reply = reply


def _drop_types(hub: RestoreIdentityHub) -> None:
    """A list reports its rows without kind and apiVersion, as an API server may."""

    def reply(_hub, name, payload):
        for item in payload["items"] if name is None else []:
            del item["kind"], item["apiVersion"]

    hub.reply = reply


INVENTORY_CASES: tuple[Case, ...] = (
    *IDENTITY_CASES,
    Case(
        "one-name-listed-twice",
        0,
        (restore(CUSTOM), restore(PASSIVE)),
        _list_twice,
        fails=True,
        says=(PASSIVE, "more than once", _RERUN),
        left={CUSTOM: f"uid-read-{CUSTOM}", PASSIVE: f"uid-read-{PASSIVE}"},
    ),
    Case(
        "listed-in-another-namespace",
        0,
        (restore(PASSIVE),),
        _misreport(lambda hub: True, namespace="default"),
        fails=True,
        says=(PASSIVE, "metadata.namespace"),
        left={PASSIVE: f"uid-read-{PASSIVE}"},
    ),
    *(
        Case(
            f"listed-with-{what}",
            0,
            (restore(PASSIVE),),
            _misreport(lambda hub: True, **changes),
            fails=True,
            says=(PASSIVE, "kind or apiVersion"),
            left={PASSIVE: f"uid-read-{PASSIVE}"},
        )
        for what, changes in _WRONG_IDENTITY
        if set(changes) & {"kind", "apiVersion"}
    ),
    Case("listed-without-kind-and-apiVersion", 0, (restore(PASSIVE),), _drop_types, writes=(("DELETE", PASSIVE, 200),)),
    *(
        Case(
            f"inventory-{what}",
            0,
            (restore(PASSIVE),),
            _list_of_another_type(lambda hub: True, **page),
            fails=True,
            left={PASSIVE: f"uid-read-{PASSIVE}"},
        )
        for what, page in _WRONG_LIST
    ),
    # The first Restore could be deleted; the second one's name shows that the list cannot be trusted.
    *(
        Case(
            f"listed-with-a-{what}-name",
            0,
            (restore(PASSIVE), restore(name, uid="uid-odd-name")),
            fails=True,
            says=("without a usable metadata.name",),
            left={PASSIVE: f"uid-read-{PASSIVE}", name: "uid-odd-name"},
        )
        for what, name in (("blank", "   "), ("padded", f" {CUSTOM}"))
    ),
    Case(
        "inventory-redirected",
        0,
        (restore(PASSIVE),),
        _redirected("GET", 307, frm=PASSIVE),
        fails=True,
        left={PASSIVE: f"uid-read-{PASSIVE}"},
    ),
)


def _takes_the_name_after_absence(**spec):
    """Another client creates the Restore right after the read that proved the name free."""

    def arrange(hub: RestoreIdentityHub) -> None:
        state = {"absent": False}

        def before(_hub, _method, name, _seen):
            if state["absent"] and PASSIVE not in _hub.acm:
                _replace_and_remember(PASSIVE, **spec)(_hub)
                state["absent"] = False
            elif name == PASSIVE and PASSIVE not in _hub.acm and _method == "GET":
                state["absent"] = True

        hub.before = before

    return arrange


def _after_create(change: Callable[[RestoreIdentityHub], object]):
    """Apply a change between the create and the next read of the Restore."""

    def arrange(hub: RestoreIdentityHub) -> None:
        state = {"done": False}

        def before(_hub, method, _name, _seen):
            created = any(t["method"] == "POST" and t["status"] == 201 for t in _hub.trace)
            if method == "GET" and created and not state["done"]:
                state["done"] = True
                change(_hub)

        hub.before = before

    return arrange


def _set_field(key: str, value: Any):
    def change(hub: RestoreIdentityHub) -> None:
        if value is None:
            hub.acm[PASSIVE]["spec"].pop(key)
        else:
            hub.acm[PASSIVE]["spec"][key] = value

    return change


def _mark_deleting(hub: RestoreIdentityHub) -> None:
    hub.finalizer_reads[PASSIVE] = 50
    hub.acm[PASSIVE]["metadata"]["deletionTimestamp"] = "2024-01-03T00:00:00Z"


_CREATED = ("POST", PASSIVE, 201)
_DELETED = ("DELETE", PASSIVE, 200)
# The created Restore's UID is the fake's choice; the runner compares only its prefix.
FRESH = f"uid-created-{PASSIVE}"

OLD_HUB_CASES: tuple[Case, ...] = (
    *delete_cases(PASSIVE),
    Case(
        "status-change-before-delete",
        2,
        (restore(PASSIVE),),
        on("DELETE", PASSIVE, lambda hub: hub.touch_status(PASSIVE)),
        writes=(("DELETE", PASSIVE, 409), _DELETED, _CREATED),
        left={PASSIVE: FRESH},
    ),
    Case(
        "gone-before-delete",
        5,
        (restore(PASSIVE),),
        on("DELETE", PASSIVE, lambda hub: hub.acm.pop(PASSIVE)),
        writes=(("DELETE", PASSIVE, 404), _CREATED),
        left={PASSIVE: FRESH},
    ),
    Case(
        "taken-before-create",
        9,
        (),
        _takes_the_name_after_absence(),
        fails=True,
        says=(PASSIVE, "already taken", "neither adopted nor changed"),
        writes=(("POST", PASSIVE, 409),),
        left={PASSIVE: f"uid-other-{PASSIVE}"},
        untouched=(PASSIVE,),
    ),
    Case(
        "taken-before-create-by-an-equal-restore",
        9,
        (),
        _takes_the_name_after_absence(**OLD_HUB_SPEC),
        fails=True,
        says=(PASSIVE, "already taken", "neither adopted nor changed"),
        writes=(("POST", PASSIVE, 409),),
        left={PASSIVE: f"uid-other-{PASSIVE}"},
        untouched=(PASSIVE,),
    ),
    Case(
        "read-back-another-uid",
        10,
        (),
        _after_create(_replace_and_remember(PASSIVE, **OLD_HUB_SPEC)),
        fails=True,
        says=(PASSIVE, "is not proven", f"uid-other-{PASSIVE}"),
        writes=(_CREATED,),
        left={PASSIVE: f"uid-other-{PASSIVE}"},
        untouched=(PASSIVE,),
    ),
    Case(
        "read-back-absent",
        10,
        (),
        _after_create(lambda hub: hub.acm.pop(PASSIVE)),
        fails=True,
        says=(PASSIVE, "is not proven", "absent"),
        writes=(_CREATED,),
    ),
    Case(
        "read-back-being-deleted",
        10,
        (),
        _after_create(_mark_deleting),
        fails=True,
        says=(PASSIVE, "is not proven", "being deleted"),
        writes=(_CREATED,),
        left={PASSIVE: FRESH},
    ),
    *(
        Case(
            f"read-back-{key}-{value}",
            10,
            (),
            _after_create(_set_field(key, value)),
            fails=True,
            says=(PASSIVE, "is not proven", key),
            writes=(_CREATED,),
            left={PASSIVE: FRESH},
        )
        for key, value in (
            ("veleroManagedClustersBackupName", "latest"),
            ("syncRestoreWithNewBackups", False),
            ("syncRestoreWithNewBackups", 1),
            ("cleanupBeforeRestore", None),
            ("restoreSyncInterval", "20m"),
            ("restoreSyncInterval", 10),
            ("restoreSyncInterval", None),
        )
    ),
    *(
        Case(
            f"read-reports-{what}",
            8,
            (restore(PASSIVE),),
            _misreport(lambda hub: True, **metadata),
            fails=True,
            says=(PASSIVE, "could not be read", _UNREADABLE),
            left={PASSIVE: f"uid-read-{PASSIVE}"},
        )
        for what, metadata in _WRONG_IDENTITY
    ),
    *(
        Case(
            f"read-back-reports-{what}",
            10,
            (),
            _misreport(lambda hub: PASSIVE in hub.acm, **metadata),
            fails=True,
            says=(PASSIVE, "could not be read", _UNREADABLE),
            writes=(_CREATED,),
            left={PASSIVE: FRESH},
        )
        for what, metadata in _WRONG_IDENTITY
    ),
    Case(
        "read-redirected-to-a-missing-name",
        8,
        (restore(PASSIVE),),
        _redirected("GET", 307, frm=PASSIVE, to="another-restore"),
        fails=True,
        says=(PASSIVE, "could not be read", _UNREADABLE),
        left={PASSIVE: f"uid-read-{PASSIVE}"},
    ),
    Case(
        "create-redirected-to-itself",
        9,
        (),
        _redirected("POST", 307, frm=PASSIVE),
        fails=True,
        says=(PASSIVE, "was not confirmed", "Rerun finalization"),
        writes=(("POST", PASSIVE, 307),),
    ),
    Case(
        "create-redirected-to-an-equal-restore-of-another-client",
        9,
        (),
        _redirected(
            "POST", 303, on("POST", PASSIVE, _replace_and_remember(PASSIVE, **OLD_HUB_SPEC)), frm=PASSIVE, to=PASSIVE
        ),
        fails=True,
        says=(PASSIVE, "was not confirmed", "Rerun finalization"),
        writes=(("POST", PASSIVE, 303),),
        left={PASSIVE: f"uid-other-{PASSIVE}"},
        untouched=(PASSIVE,),
    ),
    Case("absent-then-created", 11, (), writes=(_CREATED,), left={PASSIVE: FRESH}),
    Case(
        "lingers-after-delete",
        6,
        (restore(PASSIVE),),
        _linger(PASSIVE),
        writes=(_DELETED, _CREATED),
        left={PASSIVE: FRESH},
    ),
    Case("replaced", 11, (restore(PASSIVE),), writes=(_DELETED, _CREATED), left={PASSIVE: FRESH}),
    Case(
        "replaced-and-reconciled-by-the-controller",
        11,
        (restore(PASSIVE),),
        _after_create(lambda hub: hub.reconcile(PASSIVE)),
        writes=(_DELETED, _CREATED),
        left={PASSIVE: FRESH},
    ),
)


def check(case: Case, hub: RestoreIdentityHub, *, failed: bool, output: str) -> None:
    """Judge one finished run of `case`; the request trace is the failure message."""
    context = f"{hub.explain()}\n---\n{output[-6000:]}"
    assert failed is case.fails, context
    # Every request on the wire counts: a write that the client's transport repeats is a second write.
    assert tuple(hub.restore_writes()) == case.writes, context
    for delete in hub.deletes():
        # The property itself: no DELETE is ever sent by name only.
        assert set((delete["body"] or {}).get("preconditions") or {}) == {"uid", "resourceVersion"}, context
    left = {name: item["metadata"].get("uid", "") for name, item in hub.acm.items()}
    assert set(left) == set(case.left), context
    for name, uid in case.left.items():
        assert left[name].startswith(uid) if uid == FRESH else left[name] == uid, context
    for name in case.untouched:
        assert hub.acm[name] == hub.snapshots[name], context
    collapsed = " ".join(output.split())
    for fragment in case.says:
        assert fragment in collapsed, f"missing: {fragment}\n{context}"
