#!/usr/bin/python
# -*- coding: utf-8 -*-
# SPDX-License-Identifier: MIT
"""Apply one server-guarded PATCH, DELETE or CREATE to an ACM Restore."""

from __future__ import annotations

DOCUMENTATION = r"""
---
module: acm_restore_guarded_mutation
short_description: Apply one server-guarded PATCH, DELETE or CREATE to an ACM Restore
version_added: "1.8.0"
description:
  - Submits exactly one request to a single ACM Restore, guarded so the API server applies
    it only while the Restore is still the object the caller proved.
  - With C(kind=BackupSchedule) only C(action=create) is accepted. It is the create-only write
    of finalization's BackupSchedule collision repair (issue 341), with the same one-POST,
    never-reconciled semantics as a Restore create.
  - C(action=patch) sends one RFC 6902 JSON Patch (C(application/json-patch+json)) whose
    C(test) operations bind the exact C(metadata.uid), C(metadata.resourceVersion) and raw
    C(spec.veleroManagedClustersBackupName) before a C(replace) of that field with
    C(latest). Nothing else is mutated.
  - C(action=delete) sends a DELETE whose preconditions carry both the expected UID and
    the expected resourceVersion. It does not wait for the Restore to disappear.
  - C(action=create) sends exactly one POST of C(body). A 409 is C(reason=already_exists)
    with C(conflict=true) and is never reconciled by reading the existing object; a
    timeout or any other failure is C(unverifiable). The create is accepted only when the
    response names the requested Restore with a non-empty C(metadata.uid) and
    C(metadata.resourceVersion); its C(generation) is published only from that response.
    Callers still owe a strict post-create read.
  - A failed JSON Patch test or a precondition conflict (HTTP 409, 412 or, for a patch,
    422) fails with C(conflict=true); the request mutated nothing and is never retried or
    replaced by an unguarded request. A retry must start again from a fresh read.
  - A timeout or transport failure is not acceptance, including one while reading the
    response. A PATCH is accepted only when its response carries the proved
    C(metadata.uid) and a non-empty C(metadata.resourceVersion); only then is its
    C(generation) published, and when it omits one C(generation_reported) is false. A
    response with any other identity, or with a C(generation) that is present but not a
    positive integer, fails with C(reason=malformed_response); this holds for a create too.
    A 2xx response of any action whose body is not a decodable JSON object fails with
    C(reason=malformed_response) and is never acceptance.
  - Owns no read, polling or phase policy. Check mode makes no API call and reports the
    prediction in C(would_change).
options:
  kubeconfig:
    description:
      - Path to the kubeconfig routing this request. Required; there is no ambient or
        default context fallback.
    type: str
    required: true
  context:
    description:
      - Kubernetes context name within C(kubeconfig). Required for the same reason.
    type: str
    required: true
  action:
    description: The single guarded request to submit.
    type: str
    required: true
    choices: [patch, delete, create]
  api_version:
    description: API version of the Restore.
    type: str
    required: true
    choices: [cluster.open-cluster-management.io/v1beta1]
  kind:
    description:
      - Kind of the target. C(BackupSchedule) is accepted only with C(action=create).
    type: str
    required: true
    choices: [Restore, BackupSchedule]
  namespace:
    description: Namespace of the target.
    type: str
    required: true
  name:
    description: Name of the target.
    type: str
    required: true
  expected_uid:
    description:
      - The C(metadata.uid) the caller proved. May not be empty. Required for, and only
        accepted with, C(action=patch) and C(action=delete).
    type: str
    required: false
  expected_resource_version:
    description:
      - The C(metadata.resourceVersion) the caller proved. May not be empty. Required for,
        and only accepted with, C(action=patch) and C(action=delete).
    type: str
    required: false
  body:
    description:
      - The complete object to create. Its C(apiVersion), C(kind) and C(metadata.name) and
        C(metadata.namespace) must equal the other options. Required for, and only accepted
        with, C(action=create).
    type: dict
    required: false
  expected_managed_clusters_backup_name:
    description:
      - The exact raw C(spec.veleroManagedClustersBackupName) the caller proved, compared
        without trimming or case folding. Required for, and only accepted with,
        C(action=patch).
    type: str
    required: false
  replacement_managed_clusters_backup_name:
    description:
      - The replacement value. Only C(latest) is accepted. Required for, and only accepted
        with, C(action=patch).
    type: str
    required: false
    choices: [latest]
  request_timeout:
    description:
      - Per-request timeout in seconds. Must be a positive finite number.
    type: float
    required: false
notes:
  - Invoking tasks must set no_log on the task. Module output carries only a stable
    reason, the conflict flag and the non-secret Restore identity, but the task arguments
    include a kubeconfig path.
author:
  - ACM Switchover Contributors (@tomazb)
"""

EXAMPLES = r"""
- name: Point the proved passive sync Restore at the latest ManagedClusters backup
  tomazb.acm_switchover.acm_restore_guarded_mutation:
    kubeconfig: "{{ acm_switchover_hubs.secondary.kubeconfig }}"
    context: "{{ acm_switchover_hubs.secondary.context }}"
    action: patch
    api_version: cluster.open-cluster-management.io/v1beta1
    kind: Restore
    namespace: open-cluster-management-backup
    name: restore-acm-passive-sync
    expected_uid: "{{ _restore_proved_uid }}"
    expected_resource_version: "{{ _restore_proved_resource_version }}"
    expected_managed_clusters_backup_name: "{{ _restore_proved_managed_clusters_raw }}"
    replacement_managed_clusters_backup_name: latest
  no_log: true
"""

RETURN = r"""
changed:
  description:
    - True only when this invocation's guarded request was accepted and changed the
      Restore. A patch whose proved raw value was already C(latest) reports false.
  returned: always
  type: bool
would_change:
  description: In check mode, whether a real run would change the Restore.
  returned: always
  type: bool
accepted:
  description:
    - Whether the guarded request was accepted and, for a patch, its response identified
      the proved Restore.
  returned: always
  type: bool
http_accepted:
  description:
    - Diagnostic only. Whether the API server answered the request with success, even
      when the response could not be verified (C(reason=malformed_response)). Never
      evidence of an applied change.
  returned: always
  type: bool
conflict:
  description:
    - True when the server rejected the request because the live Restore is not the
      proved one. Nothing was mutated.
  returned: always
  type: bool
reason:
  description:
    - Closed classification of the outcome.
    - C(ok), C(predicted) (check mode), C(precondition_failed), C(not_found),
      C(already_exists) (a create whose name is taken), C(unverifiable), C(invalid_input)
      or C(malformed_response) (a successful PATCH or CREATE whose response lacks the proved
      or requested identity or a resourceVersion, or a successful request of any action whose
      body is not a JSON object; the module fails).
  returned: always
  type: str
  sample: ok
uid:
  description:
    - For an accepted patch or create, the response's C(metadata.uid); for an accepted
      delete, the UID its precondition bound. Otherwise null.
  returned: always
  type: str
resource_version:
  description:
    - For an accepted patch or create, the response's C(metadata.resourceVersion); for an
      accepted delete, the resourceVersion its precondition bound. Otherwise null.
  returned: always
  type: str
generation:
  description:
    - The positive integer C(metadata.generation) of an accepted PATCH or CREATE response;
      null when the response omits it. Never inferred.
  returned: when action is patch or create
  type: int
generation_reported:
  description: Whether an accepted PATCH or CREATE response carried an integer generation.
  returned: when action is patch or create
  type: bool
"""


import json  # noqa: E402

from ansible.module_utils.basic import AnsibleModule  # noqa: E402

from ansible_collections.tomazb.acm_switchover.plugins.module_utils.k8s_auth_env import (  # noqa: E402
    refuse_k8s_auth_env,
)
from ansible_collections.tomazb.acm_switchover.plugins.module_utils.uid_guarded_delete import (  # noqa: E402
    DEFAULT_REQUEST_TIMEOUT,
    GuardedDeleteError,
    api_status,
    build_dynamic_client,
    normalize_timeout,
    validate_namespace_scope,
)

RESTORE_API_VERSION = "cluster.open-cluster-management.io/v1beta1"
RESTORE_KIND = "Restore"
RESTORE_RESOURCE_NAME = "restores"
BACKUP_SCHEDULE_KIND = "BackupSchedule"
# The discovery resource name for each accepted kind; BackupSchedule takes only a create.
_RESOURCE_NAMES = {RESTORE_KIND: RESTORE_RESOURCE_NAME, BACKUP_SCHEDULE_KIND: "backupschedules"}

# Mirrored from lib/kube_client.py; the two test suites hold the same vectors.
GUARDED_PATCH_CONTENT_TYPE = "application/json-patch+json"
GUARDED_PATCH_REPLACEMENT_MANAGED_CLUSTERS_BACKUP_NAME = "latest"
# A failed `test` operation or a conditional conflict: the atomic PATCH mutated nothing.
GUARDED_PATCH_CONFLICT_STATUSES = frozenset({409, 412, 422})
GUARDED_DELETE_CONFLICT_STATUSES = frozenset({409, 412})
_MANAGED_CLUSTERS_BACKUP_NAME_PATH = "/spec/veleroManagedClustersBackupName"
_PATCH_ONLY_OPTIONS = ("expected_managed_clusters_backup_name", "replacement_managed_clusters_backup_name")

REASON_OK = "ok"
REASON_PREDICTED = "predicted"
REASON_PRECONDITION_FAILED = "precondition_failed"
REASON_NOT_FOUND = "not_found"
REASON_UNVERIFIABLE = "unverifiable"
REASON_INVALID_INPUT = "invalid_input"
REASON_ALREADY_EXISTS = "already_exists"
_GUARDED_IDENTITY_OPTIONS = ("expected_uid", "expected_resource_version")
REASON_MALFORMED_RESPONSE = "malformed_response"


def _argument_spec() -> dict:
    return {
        "kubeconfig": {"type": "str", "required": True},
        "context": {"type": "str", "required": True},
        "action": {"type": "str", "required": True, "choices": ["patch", "delete", "create"]},
        "api_version": {"type": "str", "required": True, "choices": [RESTORE_API_VERSION]},
        "kind": {"type": "str", "required": True, "choices": [RESTORE_KIND, BACKUP_SCHEDULE_KIND]},
        "namespace": {"type": "str", "required": True},
        "name": {"type": "str", "required": True},
        "expected_uid": {"type": "str", "required": False},
        "expected_resource_version": {"type": "str", "required": False},
        "body": {"type": "dict", "required": False},
        "expected_managed_clusters_backup_name": {"type": "str", "required": False},
        "replacement_managed_clusters_backup_name": {
            "type": "str",
            "required": False,
            "choices": [GUARDED_PATCH_REPLACEMENT_MANAGED_CLUSTERS_BACKUP_NAME],
        },
        "request_timeout": {"type": "float", "required": False},
    }


def build_guarded_restore_patch(
    *,
    uid: str,
    resource_version: str,
    expected_managed_clusters_backup_name: str,
    replacement_managed_clusters_backup_name: str,
) -> list[dict]:
    """The RFC 6902 document: three exact `test` operations, then the `replace`.

    Values are compared exactly; none is trimmed or normalized here.
    """
    for field, value in (
        ("expected_uid", uid),
        ("expected_resource_version", resource_version),
        ("expected_managed_clusters_backup_name", expected_managed_clusters_backup_name),
    ):
        if not isinstance(value, str) or not value:
            raise ValueError(f"A non-empty {field} is required for a guarded Restore patch.")
    _require_unpadded_identity(uid, resource_version)
    if replacement_managed_clusters_backup_name != GUARDED_PATCH_REPLACEMENT_MANAGED_CLUSTERS_BACKUP_NAME:
        raise ValueError("The guarded Restore patch only replaces veleroManagedClustersBackupName with 'latest'.")
    return [
        {"op": "test", "path": "/metadata/uid", "value": uid},
        {"op": "test", "path": "/metadata/resourceVersion", "value": resource_version},
        {"op": "test", "path": _MANAGED_CLUSTERS_BACKUP_NAME_PATH, "value": expected_managed_clusters_backup_name},
        {
            "op": "replace",
            "path": _MANAGED_CLUSTERS_BACKUP_NAME_PATH,
            "value": replacement_managed_clusters_backup_name,
        },
    ]


def classify_failure(exc: BaseException, conflict_statuses: frozenset) -> tuple[bool, str]:
    """(conflict, reason) for a failed request. Nothing from the exception is returned."""
    status = api_status(exc)
    if status in conflict_statuses:
        return True, REASON_PRECONDITION_FAILED
    if status == 404:
        return False, REASON_NOT_FOUND
    return False, REASON_UNVERIFIABLE


def _base_result(action: str) -> dict:
    result = {
        "accepted": False,
        "http_accepted": False,
        "changed": False,
        "would_change": False,
        "conflict": False,
        "reason": REASON_UNVERIFIABLE,
        "uid": None,
        "resource_version": None,
    }
    if action in ("patch", "create"):
        result.update(generation=None, generation_reported=False)
    return result


def _reject_json_constant(constant):
    """`json.loads` hook: NaN and the infinities are not JSON, so a body carrying one is malformed."""
    raise ValueError(f"non-JSON constant {constant}")


def _decode_response(body):
    """The decoded response mapping, or None when the body is not a JSON object."""
    try:
        response = json.loads(body.decode("utf-8"), parse_constant=_reject_json_constant)
    except Exception:  # noqa: BLE001 -- an undecodable body is a malformed response
        return None
    return response if isinstance(response, dict) else None


def _is_generation(value) -> bool:
    """A Kubernetes metadata.generation: a positive integer, never a boolean."""
    return isinstance(value, int) and not isinstance(value, bool) and value >= 1


def _is_response_identity(value) -> bool:
    """A response metadata.uid or metadata.resourceVersion: non-empty, without surrounding whitespace."""
    return isinstance(value, str) and bool(value) and value == value.strip()


def _record_patch_response(result: dict, body, expected_uid: str, would_change: bool) -> None:
    """Verify the accepted response's identity, and only then publish it and its generation.

    A missing or different UID, or a missing resourceVersion, is not verified acceptance:
    the result stays `malformed_response` with no identity or generation evidence, as does a
    present generation that is not a positive integer. An omitted generation under a valid
    identity is reported, never inferred.
    """
    result.update(http_accepted=True, reason=REASON_MALFORMED_RESPONSE)
    metadata = body.get("metadata") if body is not None else None
    if not isinstance(metadata, dict):
        return
    revision = metadata.get("resourceVersion")
    if metadata.get("uid") != expected_uid or not _is_response_identity(revision):
        return
    # Only an omitted generation falls back to the strict re-read (C section 5.1); a present
    # invalid one is a malformed response (J section 1b).
    if "generation" in metadata and not _is_generation(metadata["generation"]):
        return
    result.update(accepted=True, changed=would_change, reason=REASON_OK, uid=expected_uid, resource_version=revision)
    if "generation" in metadata:
        result.update(generation=metadata["generation"], generation_reported=True)


def _require_unpadded_identity(uid: str, resource_version: str) -> None:
    """Refuse an identity with surrounding whitespace: it names no live object."""
    for option, value in (("expected_uid", uid), ("expected_resource_version", resource_version)):
        if value != value.strip():
            raise ValueError(f"{option} may not carry surrounding whitespace.")


def _require_create_body(params: dict) -> None:
    """The create body must describe exactly the Restore the options name."""
    body = params.get("body")
    metadata = body.get("metadata") if isinstance(body, dict) else None
    if (
        not isinstance(metadata, dict)
        or body.get("apiVersion") != params["api_version"]
        or body.get("kind") != params["kind"]
        or metadata.get("name") != params["name"]
        or metadata.get("namespace") != params["namespace"]
    ):
        raise ValueError(f"body must be the {params['kind']} named by api_version, kind, namespace and name.")


def _record_create_response(result: dict, body, name: str) -> None:
    """Accept a create only when its response names the requested Restore (create_restore_guarded).

    An omitted generation under a valid identity is reported, never inferred; a present
    generation that is not a positive integer is a malformed response.
    """
    result.update(http_accepted=True, reason=REASON_MALFORMED_RESPONSE)
    metadata = body.get("metadata") if body is not None else None
    if not isinstance(metadata, dict) or metadata.get("name") != name:
        return
    uid, revision = metadata.get("uid"), metadata.get("resourceVersion")
    if not _is_response_identity(uid) or not _is_response_identity(revision):
        return
    if "generation" in metadata and not _is_generation(metadata["generation"]):
        return
    result.update(accepted=True, changed=True, reason=REASON_OK, uid=uid, resource_version=revision)
    if "generation" in metadata:
        result.update(generation=metadata["generation"], generation_reported=True)


def _repeat_only_reads(api_client) -> None:
    """Leave GET and HEAD to urllib3's own retries; the guarded request is never repeated (#611).

    Mirrored from lib/kube_client.py, which explains the policy and why each request carries it.
    """
    from urllib3.util import Retry

    pool_manager = api_client.rest_client.pool_manager
    urlopen = pool_manager.urlopen
    # Only connects are left: this list excludes the methods it is used for (an empty one would
    # allow them all), and TLS failures count as `other`, where urllib3 ignores the method.
    write_policy = Retry(total=3, other=0, allowed_methods=frozenset({"GET", "HEAD"}))

    def urlopen_by_method(method, url, **kwargs):
        if method.upper() not in ("GET", "HEAD"):
            # urllib3 follows a redirect through here with the retries that are left; they win.
            kwargs.setdefault("retries", write_policy)
        return urlopen(method, url, **kwargs)

    pool_manager.urlopen = urlopen_by_method


def _resolve_restore_resource(kubeconfig: str, context: str, request_timeout, kind: str = RESTORE_KIND):
    """The explicitly routed client, resolved to the target kind's resource by live discovery."""
    client = build_dynamic_client(kubeconfig, context, request_timeout)
    _repeat_only_reads(client.client)
    return client.resources.get(api_version=RESTORE_API_VERSION, kind=kind, name=_RESOURCE_NAMES[kind])


def _validated_request(params: dict):
    """(request_timeout, patch_ops, would_change), or ValueError for inputs that do not fit the action."""
    action = params["action"]
    if params["kind"] != RESTORE_KIND and action != "create":
        raise ValueError(f"kind={params['kind']} accepts only action=create.")
    if action != "patch" and any(params.get(option) is not None for option in _PATCH_ONLY_OPTIONS):
        raise ValueError(
            "expected_managed_clusters_backup_name and replacement_managed_clusters_backup_name "
            "are accepted only with action=patch."
        )
    if action == "create":
        if any(params.get(option) is not None for option in _GUARDED_IDENTITY_OPTIONS):
            raise ValueError("expected_uid and expected_resource_version are not accepted with action=create.")
        for option in ("namespace", "name"):
            if not params[option]:
                raise ValueError(f"{option} may not be empty.")
        _require_create_body(params)
        request_timeout = normalize_timeout(params.get("request_timeout"), "request_timeout", DEFAULT_REQUEST_TIMEOUT)
        return request_timeout, None, True
    if params.get("body") is not None:
        raise ValueError("body is accepted only with action=create.")
    for option in ("namespace", "name", "expected_uid", "expected_resource_version"):
        if not params[option]:
            raise ValueError(f"{option} may not be empty.")
    _require_unpadded_identity(params["expected_uid"], params["expected_resource_version"])
    request_timeout = normalize_timeout(params.get("request_timeout"), "request_timeout", DEFAULT_REQUEST_TIMEOUT)
    if action == "delete":
        return request_timeout, None, True
    patch_ops = build_guarded_restore_patch(
        uid=params["expected_uid"],
        resource_version=params["expected_resource_version"],
        expected_managed_clusters_backup_name=params["expected_managed_clusters_backup_name"],
        replacement_managed_clusters_backup_name=params["replacement_managed_clusters_backup_name"],
    )
    would_change = params["expected_managed_clusters_backup_name"] != params["replacement_managed_clusters_backup_name"]
    return request_timeout, patch_ops, would_change


def _submit(resource, params: dict, patch_ops):
    """The one guarded request. Returns its raw response body.

    No response is deserialized by the client, and its body is read here, inside the
    caller's failure boundary: a failure reading it leaves the outcome unknown and is never
    taken for acceptance. Decoding is left to the caller, as in the Python helper.
    """
    if params["action"] == "create":
        raw = resource.create(body=params["body"], namespace=params["namespace"], serialize=False)
        return raw.data
    if params["action"] == "patch":
        raw = resource.patch(
            name=params["name"],
            namespace=params["namespace"],
            body=patch_ops,
            content_type=GUARDED_PATCH_CONTENT_TYPE,
            serialize=False,
        )
        return raw.data
    raw = resource.delete(
        name=params["name"],
        namespace=params["namespace"],
        body={
            "apiVersion": "v1",
            "kind": "DeleteOptions",
            "preconditions": {
                "uid": params["expected_uid"],
                "resourceVersion": params["expected_resource_version"],
            },
        },
        serialize=False,
    )
    return raw.data


def _failure_message(action: str, name: str, conflict: bool, reason: str) -> str:
    if action == "create":
        if conflict:
            return f"The create of {name} was refused: the name is already taken. It is never adopted."
        return f"The create of {name} did not complete verifiably; it is not accepted."
    if conflict:
        return (
            f"Refusing to {action} {name}: the live Restore is no longer the proved object, "
            "and it was left unchanged. Re-prove it from a fresh read; never retry without the guard."
        )
    if reason == REASON_NOT_FOUND:
        return f"{name} was absent when the guarded {action} arrived; nothing was mutated."
    return f"The guarded {action} of {name} did not complete verifiably; it is not accepted."


def run_module(module: AnsibleModule) -> None:
    params = module.params
    action = params["action"]
    result = _base_result(action)

    def fail(msg: str, **updates) -> None:
        result.update(updates)
        module.fail_json(msg=msg, **result)

    try:
        request_timeout, patch_ops, would_change = _validated_request(params)
    except ValueError as exc:
        fail(str(exc), reason=REASON_INVALID_INPUT)
        return

    if module.check_mode:
        # No client, no discovery and no request: the prediction is all check mode reports.
        result.update(would_change=would_change, reason=REASON_PREDICTED)
        module.exit_json(**result)
        return

    try:
        resource = _resolve_restore_resource(params["kubeconfig"], params["context"], request_timeout, params["kind"])
        validate_namespace_scope(resource, params["namespace"])
    except GuardedDeleteError as exc:
        fail(exc.message, reason=REASON_UNVERIFIABLE)
        return
    except Exception:  # noqa: BLE001
        # Deliberately does not interpolate the exception: discovery failures echo
        # request content, and the kubeconfig path is itself an infrastructure detail.
        fail(
            f"Cannot resolve {params['kind']} on the target hub, so {params['name']} was not mutated.",
            reason=REASON_UNVERIFIABLE,
        )
        return

    try:
        response = _submit(resource, params, patch_ops)
    except Exception as exc:  # noqa: BLE001 -- classified immediately, never propagated raw
        if action == "create":
            # One request, never reconciled: a taken name is not this create's object, and
            # every other failure, a timeout included, leaves the outcome unknown.
            conflict = api_status(exc) == 409
            reason = REASON_ALREADY_EXISTS if conflict else REASON_UNVERIFIABLE
        else:
            conflict_statuses = (
                GUARDED_PATCH_CONFLICT_STATUSES if action == "patch" else GUARDED_DELETE_CONFLICT_STATUSES
            )
            conflict, reason = classify_failure(exc, conflict_statuses)
        fail(_failure_message(action, params["name"], conflict, reason), conflict=conflict, reason=reason)
        return

    if action == "create":
        _record_create_response(result, _decode_response(response), params["name"])
        if not result["accepted"]:
            fail(
                f"The response to the create of {params['name']} does not identify the created {params['kind']}, "
                "so the create is not verified and no generation evidence is published."
            )
            return
    elif action == "patch":
        _record_patch_response(result, _decode_response(response), params["expected_uid"], would_change)
        if not result["accepted"]:
            fail(
                f"The response to the guarded patch of {params['name']} does not identify the proved "
                "Restore, so the patch is not verified and no generation evidence is published.",
            )
            return
    else:
        if _decode_response(response) is None:
            fail(
                f"The response to the guarded delete of {params['name']} is not a JSON object, "
                "so the delete is not verified.",
                http_accepted=True,
                reason=REASON_MALFORMED_RESPONSE,
            )
            return
        result.update(
            accepted=True,
            http_accepted=True,
            changed=would_change,
            reason=REASON_OK,
            uid=params["expected_uid"],
            resource_version=params["expected_resource_version"],
        )
    module.exit_json(**result)


def main() -> None:
    module = AnsibleModule(
        argument_spec=_argument_spec(),
        required_if=[
            ("action", "patch", _PATCH_ONLY_OPTIONS + _GUARDED_IDENTITY_OPTIONS),
            ("action", "delete", _GUARDED_IDENTITY_OPTIONS),
            ("action", "create", ("body",)),
        ],
        supports_check_mode=True,
    )
    # #669: before any client exists, so a direct call or a skipped entry check cannot bypass it.
    refuse_k8s_auth_env(module)
    try:
        run_module(module)
    except SystemExit:
        raise
    except Exception:
        # Programmer and setup surprises stay inside the sanitized contract rather
        # than surfacing a traceback that may carry request or credential material.
        module.fail_json(
            msg="The guarded Restore mutation failed before it could verify anything.",
            **_base_result(module.params.get("action")),
        )


if __name__ == "__main__":
    main()
