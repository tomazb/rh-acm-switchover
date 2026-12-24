"""
Kubernetes client wrapper for ACM resources.

This module includes comprehensive input validation for Kubernetes resource
names, namespaces, and other parameters to improve security and reliability.
"""

import errno
import functools
import http
import json
import logging
import math
import socket
import ssl
import sys
import time
from contextvars import ContextVar
from typing import Any, Callable, Dict, List, NoReturn, Optional, TypedDict, TypeVar

from kubernetes import client, config
from kubernetes.client import exceptions as sdk_exceptions
from kubernetes.client.rest import ApiException
from kubernetes.config.config_exception import ConfigException
from tenacity import RetryCallState, retry, retry_if_exception, stop_after_attempt, wait_exponential
from urllib3.exceptions import HTTPError, MaxRetryError, NewConnectionError, ProtocolError, ProxyError
from urllib3.exceptions import SSLError as Urllib3SSLError
from urllib3.exceptions import TimeoutError as Urllib3TimeoutError
from urllib3.util import Retry

from lib.constants import (
    BACKUP_SCHEDULE_PLURAL,
    CLUSTER_BACKUP_API_GROUP,
    CLUSTER_BACKUP_API_VERSION,
    MANAGED_CLUSTER_API_GROUP,
    MANAGED_CLUSTER_API_VERSION,
    MANAGED_CLUSTER_PLURAL,
    RESTORE_PLURAL,
    STRICT_READ_MAX_PAGES,
    STRICT_READ_MAX_RESTARTS,
    STRICT_READ_PAGE_LIMIT,
    STRICT_READ_REASON_DISCOVERY_UNVERIFIABLE,
    STRICT_READ_REASON_INVENTORY_INCOMPLETE,
    STRICT_READ_REASON_KIND_NOT_SERVED,
    STRICT_READ_REASON_MALFORMED_RESPONSE,
    STRICT_READ_REASON_NAMESPACE_NOT_FOUND,
    STRICT_READ_REASON_OBJECT_NOT_FOUND,
    STRICT_READ_REASON_READ_FAILED,
)
from lib.exceptions import (
    FatalError,
    MalformedResponseError,
    PreconditionConflict,
    TargetDisappeared,
)
from lib.strict_read import StrictReadOutcome, StrictReadStatus
from lib.validation import InputValidator, ValidationError

logger = logging.getLogger("acm_switchover")
_T = TypeVar("_T")
_E = TypeVar("_E", bound=BaseException)


class RequestTimeoutKwargs(TypedDict):
    """The per-request timeout keyword accepted by every generated Kubernetes API method."""

    _request_timeout: int


def is_retryable_error(exception: BaseException) -> bool:
    """Check if exception is retryable.

    Handles:
    - API server errors (5xx) and rate limiting (429)
    - Network-related errors (connection failures, timeouts)
    - urllib3 errors (HTTPError, MaxRetryError, NewConnectionError, TimeoutError)
    """
    if isinstance(exception, ApiException):
        # Retry on server errors (5xx) and too many requests (429)
        return 500 <= exception.status < 600 or exception.status == 429
    # Network-related exceptions that should be retried
    if isinstance(exception, (HTTPError, MaxRetryError, NewConnectionError, Urllib3TimeoutError)):
        return True
    # Connection and timeout errors (network-specific)
    if isinstance(exception, (ConnectionError, TimeoutError)):
        return True
    # Socket timeout (specific network timeout)
    if isinstance(exception, socket.timeout):
        return True
    # OSError with network-related errno values (avoid retrying file/permission errors)
    # Use getattr for errno constants that may not exist on all platforms (e.g., Windows)
    retryable_errnos = {
        errno.ECONNREFUSED,  # Connection refused
        errno.ECONNRESET,  # Connection reset by peer
        errno.ENETUNREACH,  # Network is unreachable
        errno.ETIMEDOUT,  # Connection timed out
        errno.EAGAIN,  # Resource temporarily unavailable (may be network-related)
    }
    # Add platform-specific errno constants if available
    for errno_name in ("ECONNABORTED", "EHOSTUNREACH", "EWOULDBLOCK"):
        errno_val = getattr(errno, errno_name, None)
        if errno_val is not None:
            retryable_errnos.add(errno_val)
    if isinstance(exception, OSError) and exception.errno in retryable_errnos:
        return True
    return False


def _should_retry(exception: BaseException) -> bool:
    """Custom retry condition using is_retryable_error."""
    if not isinstance(exception, Exception):
        return False
    return is_retryable_error(exception)


def _json_object(response: object) -> Dict[str, Any]:
    """Narrow a custom-object API response to the JSON object it must be.

    The generated custom-object methods return the decoded JSON body as-is. Anything but an
    object is a malformed response: it is raised as an error, never read as absence.
    """
    if not isinstance(response, dict):
        raise MalformedResponseError(
            f"Malformed Kubernetes API response: expected a JSON object, got {type(response).__name__}"
        )
    return response


def _sanitize_created_resource_for_compare(resource: Any) -> Any:
    """Remove server-managed fields before comparing create intent vs reread object."""
    if isinstance(resource, dict):
        sanitized = {}
        for key, value in resource.items():
            if key == "status":
                continue
            if key == "metadata" and isinstance(value, dict):
                metadata = dict(value)
                for field in (
                    "resourceVersion",
                    "uid",
                    "creationTimestamp",
                    "managedFields",
                    "generation",
                    "selfLink",
                ):
                    metadata.pop(field, None)
                sanitized[key] = _sanitize_created_resource_for_compare(metadata)
                continue
            sanitized[key] = _sanitize_created_resource_for_compare(value)
        return sanitized
    if isinstance(resource, list):
        return [_sanitize_created_resource_for_compare(item) for item in resource]
    return resource


def _create_result_matches_requested_body(existing: Dict[str, Any], requested: Dict[str, Any]) -> bool:
    """Check whether a reread object is equivalent to the requested create body.

    Comparison is intentionally asymmetric: the existing object may contain extra
    server-managed or controller-populated fields, but every field requested in
    the create body must match after stripping server-managed metadata and status.
    """

    def _is_requested_subset(requested_value: Any, existing_value: Any) -> bool:
        requested_value = _sanitize_created_resource_for_compare(requested_value)
        existing_value = _sanitize_created_resource_for_compare(existing_value)

        if isinstance(requested_value, dict):
            if not isinstance(existing_value, dict):
                return False
            return all(
                key in existing_value and _is_requested_subset(value, existing_value[key])
                for key, value in requested_value.items()
            )
        if isinstance(requested_value, list):
            if not isinstance(existing_value, list) or len(requested_value) != len(existing_value):
                return False
            return all(
                _is_requested_subset(req_item, exist_item)
                for req_item, exist_item in zip(requested_value, existing_value)
            )
        return requested_value == existing_value

    return _is_requested_subset(requested, existing)


# Sentinel returned internally by a strict-list drain helper to signal that its
# whole-read attempt hit an expired continuation and must restart from page 1.
_RESTART_READ = object()

# Guarded Restore JSON Patch (R4-04). Mirrored by the collection's
# acm_restore_guarded_mutation module; tests/ansible_engine/test_restore_guarded_mutation_parity.py pins parity.
GUARDED_PATCH_CONTENT_TYPE = "application/json-patch+json"
GUARDED_PATCH_REPLACEMENT_MANAGED_CLUSTERS_BACKUP_NAME = "latest"
# A failed `test` operation or a conditional conflict: the atomic PATCH mutated nothing.
GUARDED_PATCH_CONFLICT_STATUSES = frozenset({409, 412, 422})
_MANAGED_CLUSTERS_BACKUP_NAME_PATH = "/spec/veleroManagedClustersBackupName"


def build_guarded_restore_patch(
    *,
    uid: str,
    resource_version: str,
    expected_managed_clusters_backup_name: str,
    replacement_managed_clusters_backup_name: str,
) -> List[Dict[str, Any]]:
    """Build the RFC 6902 document for the guarded passive Restore patch.

    The three `test` operations precede the `replace`, so the API server applies the
    replacement only while the object is still the proved UID, at the proved
    resourceVersion, holding the proved raw ManagedClusters backup value. Values are
    compared exactly: none is trimmed or normalized here.

    Raises:
        ValidationError: an empty identity or raw value, or a replacement other than `latest`.
    """
    for field, value in (
        ("uid", uid),
        ("resource_version", resource_version),
        ("expected_managed_clusters_backup_name", expected_managed_clusters_backup_name),
    ):
        if not isinstance(value, str) or not value:
            raise ValidationError(f"A non-empty {field} is required for a guarded Restore patch.")
    _require_unpadded_identity(uid, resource_version, "patch")
    if replacement_managed_clusters_backup_name != GUARDED_PATCH_REPLACEMENT_MANAGED_CLUSTERS_BACKUP_NAME:
        raise ValidationError("The guarded Restore patch only replaces veleroManagedClustersBackupName with 'latest'.")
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


def _require_unpadded_identity(uid: str, resource_version: str, action: str) -> None:
    """Refuse a uid or resourceVersion with surrounding whitespace: it names no live object."""
    for field, value in (("uid", uid), ("resource_version", resource_version)):
        if value != value.strip():
            raise ValidationError(f"The {field} for a guarded Restore {action} carries surrounding whitespace.")


def _is_generation(value: Any) -> bool:
    """A Kubernetes metadata.generation: a positive integer, never a boolean."""
    return isinstance(value, int) and not isinstance(value, bool) and value >= 1


def _is_response_identity(value: Any) -> bool:
    """A response `metadata.uid` or `metadata.resourceVersion`: non-empty, without surrounding whitespace."""
    return isinstance(value, str) and bool(value) and value == value.strip()


def _reject_json_constant(constant: str) -> Any:
    """`json.loads` hook: NaN and the infinities are not JSON, so a body carrying one is malformed."""
    raise ValueError(f"Malformed Kubernetes API response: non-JSON constant {constant}")


# ---------------------------------------------------------------------------------------
# The KubeClient SDK boundary (#283)
#
# Every hub request KubeClient makes through the kubernetes client runs inside `_call_sdk`.
# Nothing the SDK raises or logs while it runs leaves it: a failure is replaced by a fresh
# exception built only from approved facts (the integer HTTP status, the SDK's own
# ApiException class, the canonical HTTP phrase, the nearest built-in or urllib3 class, the
# errno, and a fixed diagnostic), and the SDK's own loggers are silenced for the duration.
# The replacement keeps every fact a caller branches on, so except clauses, retry decisions
# and 404/409/410/412/422 handling see the same failure as before.
# ---------------------------------------------------------------------------------------

# The closed set of failure categories. The boundary tags every replacement with one of them
# (`_tagged`), and a site that swallows a failure into an outcome reports it through
# `_failure_category_of`, never through the exception's text.
_CATEGORY_HTTP = "HTTP error"
_CATEGORY_TLS = "TLS error"
_CATEGORY_TIMEOUT = "timed out"
_CATEGORY_CONNECTION = "connection error"
_CATEGORY_MALFORMED = "malformed response"
_CATEGORY_REQUEST = "request failed"
_FAILURE_CATEGORIES = frozenset(
    {
        _CATEGORY_HTTP,
        _CATEGORY_TLS,
        _CATEGORY_TIMEOUT,
        _CATEGORY_CONNECTION,
        _CATEGORY_MALFORMED,
        _CATEGORY_REQUEST,
    }
)
_FAILURE_CATEGORY_ATTRIBUTE = "kube_failure_category"

_TLS_FAILURE = "Kubernetes API request failed: TLS error"
_TIMEOUT_FAILURE = "Kubernetes API request failed: timed out"
_CONNECTION_FAILURE = "Kubernetes API request failed: connection error"
_REQUEST_FAILURE = "Kubernetes API request failed"
_UNSUPPORTED_CONTENT_TYPE = "Malformed Kubernetes API response: unsupported content type"
_UNDECODABLE_BODY = "Malformed Kubernetes API response: undecodable body"
_OFF_MODEL_BODY = "Malformed Kubernetes API response: body does not match the expected model"
_NO_STANDARD_PHRASE = "HTTP status without a standard reason phrase"
_FAILURE_DIAGNOSTICS = frozenset({_TLS_FAILURE, _TIMEOUT_FAILURE, _CONNECTION_FAILURE, _REQUEST_FAILURE})
_TRANSPORT_MESSAGES = {
    _CATEGORY_TLS: _TLS_FAILURE,
    _CATEGORY_TIMEOUT: _TIMEOUT_FAILURE,
    _CATEGORY_CONNECTION: _CONNECTION_FAILURE,
    _CATEGORY_REQUEST: _REQUEST_FAILURE,
}
# The installed client's module that turns a received body into a model, and the marker in the
# names of its functions that do so (`deserialize`, `response_deserialize`, `__deserialize_model`).
_SDK_DESERIALIZER_MODULE = "kubernetes.client.api_client"
_DESERIALIZE_MARKER = "deserialize"
_MAX_TRACEBACK_FRAMES = 64

# The fixed prefix of the SDK's own status-0 reason for a content type it does not deserialize
# (37.x). Read to classify only; the rest of that reason is the response's Content-Type header.
_UNSUPPORTED_CONTENT_TYPE_REASON = "Unsupported content type"
# Modules whose exception classes a replacement may be built from: an instance holds only what
# it is constructed with. A class whose constructor needs more than a message is passed over
# for its parent.
_REPLACEMENT_MODULES = frozenset({"builtins", "urllib3.exceptions"})
_SDK_API_EXCEPTIONS = frozenset(
    cls for cls in vars(sdk_exceptions).values() if isinstance(cls, type) and issubclass(cls, ApiException)
)
_TLS_ERRORS = (Urllib3SSLError, ssl.SSLError)
# Exception links the TLS/timeout/connection classification follows, by type only.
_MAX_FAILURE_LINKS = 16

# Loggers the installed kubernetes client and urllib3 emit from while a request runs: response
# bodies (29.x `rest`), connection failures and redirect targets, and retried URLs. A filter on
# a parent logger does not see a child's records, so each emitting logger carries it.
_SDK_LOGGER_NAMES = (
    "kubernetes.client.rest",
    "urllib3.connection",
    "urllib3.connectionpool",
    "urllib3.poolmanager",
    "urllib3.response",
    "urllib3.util.retry",
)
_SDK_CALL_ACTIVE: ContextVar[bool] = ContextVar("kube_client_sdk_call_active", default=False)


class _SdkCallLogFilter(logging.Filter):
    """Drop every record of an SDK logger while a KubeClient SDK call is active in this context.

    Filters run in the emitting thread before any handler, so a record dropped here reaches no
    log. Another thread, or a call outside `_call_sdk`, keeps its records.
    """

    def filter(self, record: logging.LogRecord) -> bool:
        return not _SDK_CALL_ACTIVE.get()


# One stateless instance, registered once at import (serialized by the import lock), before
# any KubeClient call can run.
_SDK_LOG_FILTER = _SdkCallLogFilter()
for _logger_name in _SDK_LOGGER_NAMES:
    logging.getLogger(_logger_name).addFilter(_SDK_LOG_FILTER)


def _tagged(replacement: _E, category: str) -> _E:
    """Tag a replacement with its failure category. The only writer of the category attribute;
    a value outside the closed set is recorded as `request failed`."""
    setattr(
        replacement,
        _FAILURE_CATEGORY_ATTRIBUTE,
        category if category in _FAILURE_CATEGORIES else _CATEGORY_REQUEST,
    )
    return replacement


def _failure_category_of(exc: BaseException) -> str:
    """The fixed category the boundary tagged `exc` with, else `request failed`.

    The only reader of the category attribute, and the one way a site that swallows a failure
    may describe it beyond its HTTP status and class name: the value is always one of the
    closed set of constants, never text taken from the exception.
    """
    category = getattr(exc, _FAILURE_CATEGORY_ATTRIBUTE, None)
    if isinstance(category, str) and category in _FAILURE_CATEGORIES:
        return category
    return _CATEGORY_REQUEST


def _transport_category(raw: BaseException) -> str:
    """The fixed category of a request failure, decided by exception type only.

    Follows the links that wrap a transport failure, and nothing else: a status-0 ApiException's
    cause and context (the SDK raises one while handling urllib3's SSLError), MaxRetryError's
    `reason` and ProxyError's `original_error`. Bounded and cycle-safe.
    """
    seen: set = set()
    found: List[BaseException] = []
    pending: List[Any] = [raw]
    while pending and len(found) < _MAX_FAILURE_LINKS:
        current = pending.pop()
        if not isinstance(current, BaseException) or id(current) in seen:
            continue
        seen.add(id(current))
        found.append(current)
        if isinstance(current, ApiException):
            if current.status == 0:
                pending.extend((current.__cause__, current.__context__))
        elif isinstance(current, MaxRetryError):
            pending.append(current.reason)
        elif isinstance(current, ProxyError):
            pending.append(current.original_error)
    if any(isinstance(link, _TLS_ERRORS) for link in found):
        return _CATEGORY_TLS
    # NewConnectionError subclasses urllib3's ConnectTimeoutError, so it is decided first.
    if any(isinstance(link, NewConnectionError) for link in found):
        return _CATEGORY_CONNECTION
    if any(isinstance(link, (Urllib3TimeoutError, TimeoutError)) for link in found):
        return _CATEGORY_TIMEOUT
    if any(isinstance(link, (ProtocolError, ConnectionError)) for link in found):
        return _CATEGORY_CONNECTION
    return _CATEGORY_REQUEST


def _is_unsupported_content_type(exc: ApiException) -> bool:
    return exc.status == 0 and isinstance(exc.reason, str) and exc.reason.startswith(_UNSUPPORTED_CONTENT_TYPE_REASON)


def _is_undecodable_body(raw: BaseException) -> bool:
    """A received body the client could not decode, by exception type only."""
    return isinstance(raw, (json.JSONDecodeError, UnicodeDecodeError)) or type(raw) is LookupError


def _raised_while_deserializing(raw: BaseException) -> bool:
    """Whether `raw` was raised while the installed client turned a received body into a model.

    Reads only code identity from the traceback (each frame's module and function name), never
    a value: deserialization runs only after a response arrived, so a failure there is a
    malformed response, while the same class raised preparing the request is not.
    """
    tb = raw.__traceback__
    for _ in range(_MAX_TRACEBACK_FRAMES):
        if tb is None:
            return False
        frame = tb.tb_frame
        if frame.f_globals.get("__name__") == _SDK_DESERIALIZER_MODULE and _DESERIALIZE_MARKER in frame.f_code.co_name:
            return True
        tb = tb.tb_next
    return False


def _safe_api_exception(raw: ApiException) -> ApiException:
    """The SDK's own ApiException class with the integer status and a fixed reason.

    The reason is the canonical HTTP phrase, or a fixed diagnostic for status 0 (the SDK's own
    TLS, content-type and value-parse failures), a missing or invalid status (published as 0,
    which no caller retries) and a status without a standard phrase. Never None: callers
    format it.
    """
    status = raw.status if type(raw.status) is int else 0
    if status == 0:
        if _is_unsupported_content_type(raw):
            category, reason = _CATEGORY_MALFORMED, _UNSUPPORTED_CONTENT_TYPE
        elif _raised_while_deserializing(raw):
            # 29.x raises its own status-0 ApiException for a value it cannot parse (a timestamp).
            category, reason = _CATEGORY_MALFORMED, f"{_OFF_MODEL_BODY} ({type(raw).__name__})"
        else:
            category = _transport_category(raw)
            reason = _TRANSPORT_MESSAGES[category]
    else:
        category = _CATEGORY_HTTP
        try:
            reason = http.HTTPStatus(status).phrase
        except ValueError:
            reason = _NO_STANDARD_PHRASE
    cls = type(raw) if type(raw) in _SDK_API_EXCEPTIONS else ApiException
    return _tagged(cls(status=status, reason=reason), category)


def _safe_failure(raw: Exception) -> Exception:
    """A fresh exception of `raw`'s nearest built-in or urllib3 class, with a fixed diagnostic.

    Walking `raw`'s own MRO keeps every except clause and `is_retryable_error` answer: a pydantic
    or parser ValueError becomes ValueError, a UnicodeDecodeError becomes UnicodeError,
    MaxRetryError becomes urllib3's HTTPError, and an OSError keeps its class and errno. The
    errno is assigned, not passed: `OSError(errno, ...)` would pick a different built-in subclass.

    A body that arrived but could not be decoded, or deserialized into the client's model, is
    named a malformed response: only the message and category say so, the class is the same.
    """
    if _is_undecodable_body(raw):
        category, message = _CATEGORY_MALFORMED, f"{_UNDECODABLE_BODY} ({type(raw).__name__})"
    elif _raised_while_deserializing(raw):
        category, message = _CATEGORY_MALFORMED, f"{_OFF_MODEL_BODY} ({type(raw).__name__})"
    else:
        category = _transport_category(raw)
        message = _TRANSPORT_MESSAGES[category]
    for family in type(raw).__mro__:
        if family.__module__ not in _REPLACEMENT_MODULES or not issubclass(family, Exception):
            continue
        try:
            replacement = family(message)
        except TypeError:  # its constructor needs more than a message: try the next class up
            continue
        if isinstance(replacement, OSError):
            replacement.errno = getattr(raw, "errno", None)
        return _tagged(replacement, category)
    return _tagged(Exception(message), category)


def _malformed_body(raw: Exception, inherited: Optional[BaseException]) -> Optional[Exception]:
    """Classify a custom-object response the installed client could not decode, else None.

    What the generated custom-object methods raise for an undecodable 2xx body differs by
    client version: JSONDecodeError, UnicodeDecodeError, or (37.x) LookupError for an unknown
    response charset and a status-0 ApiException for a content type it does not deserialize.
    None of them is an HTTP error, so each is a malformed response. An HTTP error that decoding
    interrupted keeps its status, unless that error was already being handled when the request
    started (say, the 409 a create is reconciling): it is not this response's outcome.
    """
    if _is_undecodable_body(raw):
        http_error = raw.__context__
        if (
            isinstance(http_error, ApiException)
            and http_error is not inherited
            and type(http_error.status) is int
            and http_error.status > 0
            and not 200 <= http_error.status <= 299
        ):
            return _safe_api_exception(http_error)
        return _tagged(
            MalformedResponseError(f"{_UNDECODABLE_BODY} ({type(raw).__name__})"),
            _CATEGORY_MALFORMED,
        )
    if isinstance(raw, ApiException) and _is_unsupported_content_type(raw):
        return _tagged(MalformedResponseError(_UNSUPPORTED_CONTENT_TYPE), _CATEGORY_MALFORMED)
    return None


def _raise_alone(replacement: BaseException) -> NoReturn:
    """Raise `replacement` without the exception its caller may be handling as its context."""
    try:
        raise replacement
    finally:
        replacement.__context__ = None


def _call_sdk(operation: Callable[[], _T], *, malformed_body: bool = False) -> _T:
    """Run one KubeClient SDK operation inside the #283 boundary.

    `operation` is the whole SDK step, from request preparation to the last body read or
    model conversion. It runs exactly once; retry stays with the caller. While it runs, the
    SDK's loggers are silenced in this context. If it fails, a safe replacement is raised in
    its place, outside the handler, so no link to the SDK's exception survives. With
    `malformed_body`, a custom-object body the client could not decode is classified first
    (`_malformed_body`). A process interrupt is not an `Exception` and passes through.
    """
    inherited = sys.exc_info()[1]
    active = _SDK_CALL_ACTIVE.set(True)
    try:
        return operation()
    except Exception as raw:
        replacement = _malformed_body(raw, inherited) if malformed_body else None
        if replacement is None:
            replacement = _safe_api_exception(raw) if isinstance(raw, ApiException) else _safe_failure(raw)
    finally:
        _SDK_CALL_ACTIVE.reset(active)
    _raise_alone(replacement)


def _failure_summary(exc: BaseException) -> str:
    """Status or fixed category only, for a retry log line."""
    if isinstance(exc, ApiException):
        return f"HTTP {exc.status}"
    if exc.args and exc.args[-1] in _FAILURE_DIAGNOSTICS:
        return f"{type(exc).__name__} ({exc.args[-1]})"
    return type(exc).__name__


def _log_retry(retry_state: RetryCallState) -> None:
    """tenacity `before_sleep`: called only after a failed attempt that will be retried."""
    logger.debug(
        "Retrying %s in %s seconds after %s",
        getattr(retry_state.fn, "__qualname__", "Kubernetes API call"),
        retry_state.next_action.sleep,
        _failure_summary(retry_state.outcome.exception()),
    )


def _published(retried: Callable[..., Any]) -> Callable[..., Any]:
    """`retried` (a tenacity-wrapped function) with its final exception detached from the
    caller's: tenacity re-raises the last attempt's exception from its own frame, where Python
    attaches whatever the caller is handling as that exception's context."""

    @functools.wraps(retried)
    def wrapper(*args: Any, **kwargs: Any) -> Any:
        inherited = sys.exc_info()[1]
        try:
            return retried(*args, **kwargs)
        except Exception as exc:
            if inherited is not None and exc.__context__ is inherited:
                exc.__context__ = None
            raise

    return wrapper


_retry_api_call = retry(
    retry=retry_if_exception(_should_retry),
    wait=wait_exponential(multiplier=1, min=1, max=10),
    stop=stop_after_attempt(5),
    before_sleep=_log_retry,
    reraise=True,
)

# Advisory reads retry the same way but log nothing between attempts.
_retry_api_call_advisory = retry(
    retry=retry_if_exception(_should_retry),
    wait=wait_exponential(multiplier=1, min=1, max=10),
    stop=stop_after_attempt(5),
    reraise=True,
)


def retry_api_call(func: Callable[..., Any]) -> Callable[..., Any]:
    """Standard retry decorator for API calls: 5xx/429 and transport failures, five attempts."""
    return _published(_retry_api_call(func))


def retry_api_call_advisory(func: Callable[..., Any]) -> Callable[..., Any]:
    """Retry decorator without between-attempt logging."""
    return _published(_retry_api_call_advisory(func))


def api_call(
    not_found_value: Any = None,
    log_on_error: bool = True,
    resource_desc: Optional[str] = None,
) -> Callable[[Callable[..., Any]], Callable[..., Any]]:
    """
    Combined decorator for Kubernetes API calls with retry and exception handling.

    Combines retry logic (5xx/429 → exponential backoff) with standard exception handling:
    - 404 → return not_found_value
    - Retryable errors → re-raise for tenacity
    - Other errors → log and re-raise

    Args:
        not_found_value: Value to return when resource not found (404)
        log_on_error: Whether to log non-retryable errors before re-raising
        resource_desc: Description for error messages (defaults to method name)

    Usage:
        @api_call(not_found_value=None)
        def get_namespace(self, name: str) -> Optional[Dict]:
            ...
    """

    def decorator(func: Callable[..., Any]) -> Callable[..., Any]:
        desc = resource_desc or func.__name__.replace("_", " ")

        @functools.wraps(func)
        def wrapper(*args: Any, **kwargs: Any) -> Any:
            try:
                return func(*args, **kwargs)
            except ApiException as e:
                if e.status == 404:
                    return not_found_value
                if is_retryable_error(e):
                    raise
                if log_on_error:
                    logger.error("Failed to %s: HTTP %s", desc, e.status)
                raise

        # Apply retry decorator
        return retry_api_call(wrapper)

    return decorator


def _repeat_only_reads(api_client: Any) -> None:
    """Leave GET and HEAD to urllib3's own retries; let it repeat no other request, and follow no redirect (#611).

    urllib3 on its own also repeats a DELETE or PUT whose reply was lost, or that was answered 429
    or 503 with Retry-After: the second one then acts on, or reports, a hub the first already
    changed. A failed connect may still be retried, because nothing was sent. A TLS failure may
    not, because it can also come after the request was sent. Reads keep all of these retries:
    strict reads have no other retry layer.

    An API server redirects no resource request. Following one would send a write again, or answer
    for another object, so a 3xx reaches the caller as an ApiException with that status.

    Both are given with each request: the policy depends on the method, and the SDK copies
    ``configuration.retries`` into its pool before a caller can set it.
    """
    pool_manager = api_client.rest_client.pool_manager
    urlopen = pool_manager.urlopen
    # Only connects are left: this list excludes the methods it is used for (an empty one would
    # allow them all), and TLS failures count as `other`, where urllib3 ignores the method.
    write_policy = Retry(total=3, other=0, allowed_methods=frozenset({"GET", "HEAD"}))

    def urlopen_by_method(method, url, **kwargs):
        if method.upper() not in ("GET", "HEAD"):
            kwargs["retries"] = write_policy
        return urlopen(method, url, redirect=False, **kwargs)

    pool_manager.urlopen = urlopen_by_method


class KubeClient:
    """Wrapper for Kubernetes API client with ACM-specific helpers."""

    def __init__(
        self,
        context: Optional[str] = None,
        dry_run: bool = False,
        request_timeout: int = 30,
        disable_hostname_verification: bool = False,
        log_config_errors: bool = True,
    ) -> None:
        """
        Initialize Kubernetes client for specific context.

        Args:
            context: Kubernetes context name
            dry_run: If True, don't make actual changes
            request_timeout: API request timeout in seconds
            disable_hostname_verification: If True, skip TLS hostname verification (not recommended)
            log_config_errors: If True, log kubeconfig configuration failures before re-raising
        """
        self.context = context
        self.dry_run = dry_run
        self.request_timeout = request_timeout
        self.disable_hostname_verification = disable_hostname_verification

        # Build an ApiClient for this context without mutating global Kubernetes configuration.
        try:
            api_client = config.new_client_from_config(context=context, persist_config=False)
        except ConfigException as exc:
            if log_config_errors:
                logger.error(
                    "Failed to load kubeconfig for context %s: %s",
                    context or "default",
                    exc,
                )
            raise

        # Configure only this per-context ApiClient instance.
        configuration = api_client.configuration
        # Two retry layers: the HTTP client repeats reads as urllib3 does by default, and
        # @retry_api_call (Tenacity) repeats whatever it wraps. A write without that decorator is
        # therefore sent once.
        _repeat_only_reads(api_client)
        configuration.timeout = request_timeout
        # The API server URL this context resolved to, for operator messages only (#629):
        # never a token, a certificate or other kubeconfig content. Printers pass it
        # through ``lib.managed_cluster_detachment.public_api_server``.
        host = getattr(configuration, "host", None)
        self.api_server: Optional[str] = host if isinstance(host, str) else None

        if disable_hostname_verification and hasattr(configuration, "assert_hostname"):
            configuration.assert_hostname = False
            logger.warning(
                "INSECURE TLS: Hostname verification disabled for context %s. Only use in trusted labs.",
                context or "default",
            )

        # Create API clients with this specific configuration
        self.core_v1 = client.CoreV1Api(api_client)
        self.apps_v1 = client.AppsV1Api(api_client)
        self.custom_api = client.CustomObjectsApi(api_client)

        # Retained so the strict-read discovery prover reuses this exact,
        # explicitly-selected client rather than resolving a second one.
        self._api_client = api_client

        # Set timeout on API clients
        self.core_v1.api_client.configuration.timeout = request_timeout
        self.apps_v1.api_client.configuration.timeout = request_timeout
        self.custom_api.api_client.configuration.timeout = request_timeout

        logger.info(
            "Initialized Kubernetes client for context: %s (timeout: %ss)",
            context or "default",
            request_timeout,
        )

    def _request_timeout_kwargs(self, request_timeout: Optional[int] = None) -> RequestTimeoutKwargs:
        """Return Kubernetes client kwargs with an explicit per-request timeout."""
        return {"_request_timeout": (request_timeout if request_timeout is not None else self.request_timeout)}

    def _request_bytes(
        self,
        method: str,
        path: str,
        *,
        timeout: int,
        path_params: Optional[Dict[str, str]] = None,
        header_params: Optional[Dict[str, str]] = None,
        body: Any = None,
    ) -> bytes:
        """Send one authenticated request through `self._api_client` and return the raw body.

        The body is returned undecoded so callers validate it themselves. A non-2xx response
        raises the client's own `ApiException`; a timeout or a failure reading the body
        raises too, so nothing here is ever mistaken for an answer.

        The transport API changed inside the supported dependency range. kubernetes 37.x
        prepares the request with `param_serialize` and its `call_api` only sends it, without
        raising on HTTP errors; older clients take everything in one `call_api` whose
        deserialization keyword was itself renamed (`response_type` on 28.x/31.x,
        `response_types_map` on 36.x), so it is bypassed with `_preload_content=False`. The
        generation is detected by feature, never by version string. The whole exchange, the
        deferred body read included, is one `_call_sdk` operation.
        """

        def exchange() -> bytes:
            if hasattr(self._api_client, "param_serialize"):
                prepared = self._api_client.param_serialize(
                    method,
                    path,
                    path_params=path_params,
                    header_params=dict(header_params or {}),
                    body=body,
                    auth_settings=["BearerToken"],
                )
                raw = self._api_client.call_api(*prepared, _request_timeout=timeout)
                data = raw.read()
                if not 200 <= raw.status <= 299:
                    # Raises the status-specific ApiException, as the generated API methods do.
                    self._api_client.response_deserialize(raw, response_types_map={})
                return data
            # The pre-37 `call_api` signature; 37.x's type annotations do not describe it.
            legacy_call_api: Callable[..., Any] = self._api_client.call_api
            raw = legacy_call_api(
                path,
                method,
                path_params=path_params,
                header_params=dict(header_params or {}),
                body=body,
                auth_settings=["BearerToken"],
                _preload_content=False,
                _return_http_data_only=True,
                _request_timeout=timeout,
            )
            # 29.x reads the body here, on first access.
            return raw.data

        return _call_sdk(exchange)

    def _api_version_omitted(self, api_version: str) -> bool:
        """Prove omission from the live API group index after a discovery 404."""
        try:
            index = json.loads(self._request_bytes("GET", "/apis", timeout=self.request_timeout).decode("utf-8"))
        except Exception:
            return False
        if not isinstance(index, dict) or index.get("kind") != "APIGroupList":
            return False
        groups = index.get("groups")
        if not isinstance(groups, list):
            return False

        advertised = set()
        for entry in groups:
            if not isinstance(entry, dict) or not isinstance(entry.get("name"), str) or not entry["name"]:
                return False
            versions = entry.get("versions")
            if not isinstance(versions, list) or not versions:
                return False
            for api in versions:
                version = api.get("version") if isinstance(api, dict) else None
                if not isinstance(version, str) or not version or "/" in version:
                    return False
                group_version = f"{entry['name']}/{version}"
                if api.get("groupVersion") != group_version:
                    return False
                advertised.add(group_version)
        return api_version not in advertised

    def _discovery_serves(
        self,
        group: str,
        version: str,
        resource_name: str,
        *,
        request_timeout: Optional[int] = None,
    ) -> StrictReadOutcome:
        """Positively determine whether one kind is served, or fail closed.

        Kind absence is proven only by a successful, decodable discovery
        response for the requested group/version that does not list the exact
        canonical `resource_name`. A response that does not declare that
        group/version (`groupVersion` missing, empty, not a string, or another
        group/version) proves nothing about it and is an error. A discovery call that fails,
        times out, is unauthorized, or returns an unparseable body is an
        error: an unserved kind and an unreachable API server are not
        distinguishable by exception type, and the client library's own
        discovery cache swallows some failures into an empty resource list.
        """
        requested_group_version = f"{group}/{version}" if group else version
        path = f"/apis/{requested_group_version}" if group else f"/api/{version}"
        try:
            resources = self._read_discovery_resources(
                path,
                requested_group_version,
                request_timeout=request_timeout,
            )
        except ApiException as exc:
            logger.warning(
                "Discovery of %s could not be verified: HTTP %s (%s)", path, exc.status, _failure_category_of(exc)
            )
            return StrictReadOutcome.error(STRICT_READ_REASON_DISCOVERY_UNVERIFIABLE)
        except Exception as exc:
            logger.warning(
                "Discovery of %s could not be verified (%s: %s)", path, type(exc).__name__, _failure_category_of(exc)
            )
            return StrictReadOutcome.error(STRICT_READ_REASON_DISCOVERY_UNVERIFIABLE)
        if resources is None:
            return StrictReadOutcome.error(STRICT_READ_REASON_DISCOVERY_UNVERIFIABLE)
        if any(entry["name"] == resource_name for entry in resources):
            return StrictReadOutcome.from_items([])
        return StrictReadOutcome.crd_absent(STRICT_READ_REASON_KIND_NOT_SERVED)

    def _read_discovery_resources(
        self,
        path: str,
        requested_group_version: str,
        *,
        request_timeout: Optional[int] = None,
    ) -> Optional[List[Dict]]:
        """Read a fresh, validated APIResourceList. API and transport failures propagate."""
        timeout = self.request_timeout if request_timeout is None else request_timeout
        data = self._request_bytes("GET", path, timeout=timeout)
        try:
            # Decode locally for consistent validation across SDK versions.
            response = json.loads(data.decode("utf-8"))
        except Exception:
            logger.warning("Discovery of %s could not be verified (%s)", path, _CATEGORY_MALFORMED)
            return None

        if not isinstance(response, dict) or response.get("kind") != "APIResourceList":
            return None
        # A document for another group/version proves neither presence nor absence (#321).
        group_version = response.get("groupVersion")
        if not isinstance(group_version, str) or not group_version or group_version != requested_group_version:
            return None
        resources = response.get("resources")
        if not isinstance(resources, list):
            return None
        # Validate the whole document before drawing a conclusion from any entry.
        for entry in resources:
            if (
                not isinstance(entry, dict)
                or not isinstance(entry.get("name"), str)
                or not entry["name"]
                or not isinstance(entry.get("kind"), str)
                or not entry["kind"]
            ):
                return None
        return resources

    def _validate_resource_inputs(
        self,
        namespace: Optional[str] = None,
        name: Optional[str] = None,
        resource_type: str = "resource",
    ) -> None:
        """Validate namespace and/or resource name before API calls.

        Args:
            namespace: Namespace to validate (skipped if None)
            name: Resource name to validate (skipped if None)
            resource_type: Resource type for error messages (e.g., "secret", "deployment")

        Raises:
            ValidationError: If namespace or name is invalid
        """
        if namespace is not None:
            InputValidator.validate_kubernetes_namespace(namespace)
        if name is not None:
            InputValidator.validate_kubernetes_name(name, resource_type)

    @api_call(not_found_value=None, resource_desc="get namespace")
    def get_namespace(self, name: str) -> Optional[Dict]:
        """Check if namespace exists.

        Args:
            name: Namespace name

        Returns:
            Namespace dict or None if not found

        Raises:
            ValidationError: If namespace name is invalid
        """
        self._validate_resource_inputs(namespace=name)

        return _call_sdk(lambda: self.core_v1.read_namespace(name, **self._request_timeout_kwargs()).to_dict())

    def namespace_exists(self, name: str) -> bool:
        """Check if namespace exists.

        Args:
            name: Namespace name

        Returns:
            True if namespace exists

        Raises:
            ValidationError: If namespace name is invalid
        """
        return self.get_namespace(name) is not None

    @retry_api_call_advisory
    def _read_cluster_identity_namespace(self) -> Dict:
        """Read kube-system identity evidence without generic API-error logging."""
        return _call_sdk(lambda: self.core_v1.read_namespace("kube-system", **self._request_timeout_kwargs()).to_dict())

    def get_cluster_identity(self) -> Dict[str, Optional[str]]:
        """Return a stable live identity for the connected cluster."""
        namespace = self._read_cluster_identity_namespace()
        cluster_uid = ((namespace or {}).get("metadata") or {}).get("uid")
        if not cluster_uid:
            raise RuntimeError("Unable to determine cluster identity: kube-system namespace UID is unavailable")
        return {"context": self.context, "cluster_uid": cluster_uid}

    @api_call(not_found_value=[], resource_desc="list namespaces")
    def list_namespaces(self) -> List[Dict]:
        """List all namespaces.

        Returns:
            List of namespace dictionaries

        Raises:
            None (uses api_call decorator for error handling)
        """

        def list_all() -> List[Dict]:
            result = self.core_v1.list_namespace(**self._request_timeout_kwargs())
            return [ns.to_dict() for ns in (result.items or [])]

        return _call_sdk(list_all)

    @api_call(not_found_value=None, log_on_error=False)
    def get_secret(self, namespace: str, name: str) -> Optional[Dict]:
        """Get a secret by name.

        Args:
            namespace: Namespace name
            name: Secret name

        Returns:
            Secret dict or None if not found

        Raises:
            ValidationError: If namespace or secret name is invalid
        """
        self._validate_resource_inputs(namespace, name, "secret")

        return _call_sdk(
            lambda: self.core_v1.read_namespaced_secret(
                name=name,
                namespace=namespace,
                **self._request_timeout_kwargs(),
            ).to_dict()
        )

    def secret_exists(self, namespace: str, name: str) -> bool:
        """Check if a secret exists.

        Args:
            namespace: Namespace name
            name: Secret name

        Returns:
            True if secret exists

        Raises:
            ValidationError: If namespace or secret name is invalid
        """
        return self.get_secret(namespace, name) is not None

    # =============================
    # ConfigMap helpers (core/v1)
    # =============================
    @api_call(not_found_value=None, resource_desc="read configmap")
    def get_configmap(self, namespace: str, name: str) -> Optional[Dict]:
        """Get a namespaced ConfigMap as dict or None if not found.

        Args:
            namespace: Namespace name
            name: ConfigMap name

        Returns:
            ConfigMap dict or None if not found

        Raises:
            ValidationError: If namespace or ConfigMap name is invalid
        """
        self._validate_resource_inputs(namespace, name, "ConfigMap")

        return _call_sdk(
            lambda: self.core_v1.read_namespaced_config_map(
                name=name,
                namespace=namespace,
                **self._request_timeout_kwargs(),
            ).to_dict()
        )

    def _get_configmap_raw(self, namespace: str, name: str) -> Optional[Dict]:
        """Read a ConfigMap once without generic API-error logging."""
        self._validate_resource_inputs(namespace, name, "ConfigMap")

        try:
            return _call_sdk(
                lambda: self.core_v1.read_namespaced_config_map(
                    name=name,
                    namespace=namespace,
                    **self._request_timeout_kwargs(),
                ).to_dict()
            )
        except ApiException as exc:
            if exc.status == 404:
                return None
            raise

    @retry_api_call_advisory
    def get_configmap_advisory(self, namespace: str, name: str) -> Optional[Dict]:
        """Read a ConfigMap with bounded retries and no exception logging."""
        return self._get_configmap_raw(namespace, name)

    def exists_configmap(self, namespace: str, name: str) -> bool:
        """Check if ConfigMap exists.

        Args:
            namespace: Namespace name
            name: ConfigMap name

        Returns:
            True if ConfigMap exists

        Raises:
            ValidationError: If namespace or ConfigMap name is invalid
        """
        return self.get_configmap(namespace, name) is not None

    @retry_api_call
    def create_or_patch_configmap(self, namespace: str, name: str, data: Dict[str, str]) -> Dict:
        """Create or patch a ConfigMap's data field.

        Uses a create-first, patch-on-409 strategy to avoid the TOCTOU race
        inherent in read-then-create and to eliminate nested retry amplification
        that would result from calling get_configmap() (which has its own retry).

        Args:
            namespace: Namespace name
            name: ConfigMap name
            data: ConfigMap data

        Returns:
            Created or patched ConfigMap dict

        Raises:
            ValidationError: If namespace or ConfigMap name is invalid
        """
        self._validate_resource_inputs(namespace, name, "ConfigMap")

        if self.dry_run:
            logger.info(
                "[DRY-RUN] Would create/patch ConfigMap %s/%s with data keys: %s",
                namespace,
                name,
                list(data.keys()),
            )
            return {"metadata": {"name": name, "namespace": namespace}, "data": data}

        create_body = client.V1ConfigMap(
            api_version="v1",
            kind="ConfigMap",
            metadata=client.V1ObjectMeta(name=name, namespace=namespace),
            data=data,
        )
        try:
            return _call_sdk(
                lambda: self.core_v1.create_namespaced_config_map(
                    namespace=namespace,
                    body=create_body,
                    **self._request_timeout_kwargs(),
                ).to_dict()
            )
        except ApiException as e:
            if e.status == 409:
                # ConfigMap already exists (concurrent create or timeout-after-create);
                # patch to converge to the desired state.
                logger.debug(
                    "ConfigMap %s/%s already exists (409), patching instead",
                    namespace,
                    name,
                )
                return _call_sdk(
                    lambda: self.core_v1.patch_namespaced_config_map(
                        name=name,
                        namespace=namespace,
                        body={"data": data},
                        **self._request_timeout_kwargs(),
                    ).to_dict()
                )
            if is_retryable_error(e):
                raise
            logger.error("Failed to create/patch configmap %s/%s: HTTP %s", namespace, name, e.status)
            raise

    @api_call(not_found_value=True, resource_desc="delete configmap")
    def delete_configmap(self, namespace: str, name: str) -> bool:
        """Delete a ConfigMap; return True if deleted or absent.

        Args:
            namespace: Namespace name
            name: ConfigMap name

        Returns:
            True if deleted or absent

        Raises:
            ValidationError: If namespace or ConfigMap name is invalid
        """
        self._validate_resource_inputs(namespace, name, "ConfigMap")

        if self.dry_run:
            logger.info("[DRY-RUN] Would delete ConfigMap %s/%s", namespace, name)
            return True

        _call_sdk(
            lambda: self.core_v1.delete_namespaced_config_map(
                name=name, namespace=namespace, **self._request_timeout_kwargs()
            )
        )
        return True

    @api_call(not_found_value=True, resource_desc="delete pod")
    def delete_pod(self, namespace: str, name: str) -> bool:
        """Delete a Pod; return True if deleted or absent.

        Args:
            namespace: Namespace name
            name: Pod name

        Returns:
            True if deleted or absent

        Raises:
            ValidationError: If namespace or Pod name is invalid
        """
        self._validate_resource_inputs(namespace, name, "Pod")

        if self.dry_run:
            logger.info("[DRY-RUN] Would delete Pod %s/%s", namespace, name)
            return True

        _call_sdk(
            lambda: self.core_v1.delete_namespaced_pod(name=name, namespace=namespace, **self._request_timeout_kwargs())
        )
        return True

    @api_call(not_found_value=None, resource_desc="read Route")
    def get_route_host(self, namespace: str, name: str) -> Optional[str]:
        """Fetch the hostname for an OpenShift Route.

        Args:
            namespace: Namespace name
            name: Route name

        Returns:
            Route hostname or None if not found

        Raises:
            ValidationError: If namespace or Route name is invalid
        """
        self._validate_resource_inputs(namespace, name, "Route")

        route = _call_sdk(
            lambda: self.custom_api.get_namespaced_custom_object(
                group="route.openshift.io",
                version="v1",
                namespace=namespace,
                plural="routes",
                name=name,
                **self._request_timeout_kwargs(),
            ),
            malformed_body=True,
        )
        return _json_object(route).get("spec", {}).get("host")

    @api_call(not_found_value=None, log_on_error=False)
    def get_custom_resource(
        self,
        group: str,
        version: str,
        plural: str,
        name: str,
        namespace: Optional[str] = None,
    ) -> Optional[Dict]:
        """
        Get a custom resource.

        Args:
            group: API group (e.g., 'cluster.open-cluster-management.io')
            version: API version (e.g., 'v1')
            plural: Resource plural (e.g., 'managedclusters')
            name: Resource name
            namespace: Namespace (None for cluster-scoped)

        Returns:
            Resource dict or None if not found

        Raises:
            ValidationError: If resource name or namespace is invalid
        """
        self._validate_resource_inputs(namespace, name, "custom resource")

        if namespace:
            resource = _call_sdk(
                lambda: self.custom_api.get_namespaced_custom_object(
                    group=group,
                    version=version,
                    namespace=namespace,
                    plural=plural,
                    name=name,
                    **self._request_timeout_kwargs(),
                ),
                malformed_body=True,
            )
        else:
            resource = _call_sdk(
                lambda: self.custom_api.get_cluster_custom_object(
                    group=group,
                    version=version,
                    plural=plural,
                    name=name,
                    **self._request_timeout_kwargs(),
                ),
                malformed_body=True,
            )
        return _json_object(resource)

    def _get_custom_resource_raw(
        self,
        group: str,
        version: str,
        plural: str,
        name: str,
        namespace: Optional[str] = None,
    ) -> Optional[Dict]:
        """Read a custom resource once without the retry-wrapped public helper."""
        self._validate_resource_inputs(namespace, name, "custom resource")

        try:
            if namespace:
                resource = _call_sdk(
                    lambda: self.custom_api.get_namespaced_custom_object(
                        group=group,
                        version=version,
                        namespace=namespace,
                        plural=plural,
                        name=name,
                        **self._request_timeout_kwargs(),
                    ),
                    malformed_body=True,
                )
            else:
                resource = _call_sdk(
                    lambda: self.custom_api.get_cluster_custom_object(
                        group=group,
                        version=version,
                        plural=plural,
                        name=name,
                        **self._request_timeout_kwargs(),
                    ),
                    malformed_body=True,
                )
        except ApiException as e:
            if e.status == 404:
                return None
            raise
        return _json_object(resource)

    @retry_api_call_advisory
    def get_custom_resource_advisory(
        self,
        group: str,
        version: str,
        plural: str,
        name: str,
        namespace: Optional[str] = None,
    ) -> Optional[Dict]:
        """Read a custom resource with retries and no exception logging."""
        return self._get_custom_resource_raw(
            group=group,
            version=version,
            plural=plural,
            name=name,
            namespace=namespace,
        )

    @retry_api_call
    def list_custom_resources(
        self,
        group: str,
        version: str,
        plural: str,
        namespace: Optional[str] = None,
        label_selector: Optional[str] = None,
        max_items: Optional[int] = None,
    ) -> List[Dict]:
        """
        List custom resources.

        Args:
            group: API group
            version: API version
            plural: Resource plural
            namespace: Namespace (None for cluster-scoped)
            label_selector: Label selector filter
            max_items: Maximum number of items to return (None for unlimited).
                      Use this to prevent memory exhaustion on large clusters.
                      When set, a server-side `limit` is passed to the API calls.

        Returns:
            List of resource dicts, limited to max_items if specified

        Raises:
            ValidationError: If namespace is invalid
        """
        return self._list_custom_resources_raw(
            group=group,
            version=version,
            plural=plural,
            namespace=namespace,
            label_selector=label_selector,
            max_items=max_items,
        )

    def _list_custom_resources_raw(
        self,
        group: str,
        version: str,
        plural: str,
        namespace: Optional[str] = None,
        label_selector: Optional[str] = None,
        max_items: Optional[int] = None,
    ) -> List[Dict]:
        """List custom resources once without retry logging."""
        self._validate_resource_inputs(namespace=namespace)

        items: List[Dict] = []
        continue_token: Optional[str] = None

        while True:
            # Check if we've hit the limit before fetching more
            if max_items is not None and len(items) >= max_items:
                logger.debug("Hit max_items limit %d, stopping fetch", max_items)
                break

            remaining = None
            if max_items is not None:
                remaining = max_items - len(items)

            try:
                if namespace:
                    result = _call_sdk(
                        lambda: self.custom_api.list_namespaced_custom_object(
                            group=group,
                            version=version,
                            namespace=namespace,
                            plural=plural,
                            label_selector=label_selector,
                            _continue=continue_token,
                            limit=remaining,
                            **self._request_timeout_kwargs(),
                        ),
                        malformed_body=True,
                    )
                else:
                    result = _call_sdk(
                        lambda: self.custom_api.list_cluster_custom_object(
                            group=group,
                            version=version,
                            plural=plural,
                            label_selector=label_selector,
                            _continue=continue_token,
                            limit=remaining,
                            **self._request_timeout_kwargs(),
                        ),
                        malformed_body=True,
                    )
            except ApiException as e:
                if e.status == 404:
                    return []
                if is_retryable_error(e):
                    raise
                raise

            result = _json_object(result)
            page_items = result.get("items", [])

            # If we have a limit, only take what we need
            if max_items is not None:
                items.extend(page_items[:remaining])
            else:
                items.extend(page_items)

            metadata = result.get("metadata") or {}
            continue_token = metadata.get("continue")

            # Stop if no more pages or we've hit the limit
            if not continue_token or (max_items is not None and len(items) >= max_items):
                break

        return items

    @retry_api_call_advisory
    def list_custom_resources_advisory(
        self,
        group: str,
        version: str,
        plural: str,
        namespace: Optional[str] = None,
        label_selector: Optional[str] = None,
        max_items: Optional[int] = None,
    ) -> List[Dict]:
        """List custom resources with retries and no exception logging."""
        return self._list_custom_resources_raw(
            group=group,
            version=version,
            plural=plural,
            namespace=namespace,
            label_selector=label_selector,
            max_items=max_items,
        )

    def list_custom_resources_strict(
        self,
        group: str,
        version: str,
        plural: str,
        namespace: Optional[str] = None,
        label_selector: Optional[str] = None,
        kind: Optional[str] = None,
    ) -> StrictReadOutcome:
        """Strictly list one custom-resource kind, or fail closed.

        Returns ITEMS only for a positively complete inventory. No partial
        prefix is ever returned, and no failure is ever reported as empty.
        With ``kind``, a page that is not a list of that kind is a failure too.
        """
        self._validate_resource_inputs(namespace=namespace)

        served = self._discovery_serves(group, version, plural)
        if served.status is not StrictReadStatus.ITEMS:
            return served

        return self._list_discovered_custom_resources(
            group, version, plural, namespace, label_selector, expected_kind=kind
        )

    def list_optional_namespaced_resources_strict(
        self, group: str, version: str, plural: str, *, kind: str
    ) -> StrictReadOutcome:
        """List an optional namespaced custom kind across the cluster after proving its route."""
        api_version = f"{group}/{version}"
        try:
            resources = self._read_discovery_resources(f"/apis/{api_version}", api_version)
        except ApiException as exc:
            if exc.status == 404:
                if self._api_version_omitted(api_version):
                    return StrictReadOutcome.crd_absent(STRICT_READ_REASON_KIND_NOT_SERVED)
            return StrictReadOutcome.error(STRICT_READ_REASON_DISCOVERY_UNVERIFIABLE)
        except Exception:
            return StrictReadOutcome.error(STRICT_READ_REASON_DISCOVERY_UNVERIFIABLE)

        if resources is None:
            return StrictReadOutcome.error(STRICT_READ_REASON_DISCOVERY_UNVERIFIABLE)
        matches = [entry for entry in resources if entry["name"] == plural]
        if not matches:
            return StrictReadOutcome.crd_absent(STRICT_READ_REASON_KIND_NOT_SERVED)
        if len(matches) != 1 or matches[0]["kind"] != kind or matches[0].get("namespaced") is not True:
            return StrictReadOutcome.error(STRICT_READ_REASON_DISCOVERY_UNVERIFIABLE)

        return self._list_discovered_custom_resources(group, version, plural, None, None, expected_kind=kind)

    def _list_discovered_custom_resources(
        self, group, version, plural, namespace, label_selector, *, expected_kind=None
    ) -> StrictReadOutcome:
        for _ in range(STRICT_READ_MAX_RESTARTS + 1):
            outcome = self._drain_strict_list(group, version, plural, namespace, label_selector, expected_kind)
            if outcome is not _RESTART_READ:
                return outcome
        # The restart budget is spent and the continuation is still expiring.
        return StrictReadOutcome.error(STRICT_READ_REASON_INVENTORY_INCOMPLETE)

    def _drain_strict_list(self, group, version, plural, namespace, label_selector, expected_kind):
        """One whole-read attempt. Items accumulate here and escape only on success.

        `snapshot_revision` is captured from page 1 and describes the whole read (A3.0 rule 8).
        Every normal continuation page must be served at that same revision; a mismatch is a
        malformed response and fails the whole read. A restart after 410 re-enters this method,
        so the abandoned read's revision is discarded with its prefix.
        """
        items: List[Dict[str, Any]] = []
        continue_token: Optional[str] = None
        snapshot_revision: Optional[str] = None

        for _ in range(STRICT_READ_MAX_PAGES):
            try:
                if namespace:
                    page = _call_sdk(
                        lambda: self.custom_api.list_namespaced_custom_object(
                            group=group,
                            version=version,
                            namespace=namespace,
                            plural=plural,
                            label_selector=label_selector,
                            _continue=continue_token,
                            limit=STRICT_READ_PAGE_LIMIT,
                            **self._request_timeout_kwargs(),
                        )
                    )
                else:
                    page = _call_sdk(
                        lambda: self.custom_api.list_cluster_custom_object(
                            group=group,
                            version=version,
                            plural=plural,
                            label_selector=label_selector,
                            _continue=continue_token,
                            limit=STRICT_READ_PAGE_LIMIT,
                            **self._request_timeout_kwargs(),
                        )
                    )
            except ApiException as exc:
                # 410 Gone means the continuation expired: discard the prefix and
                # restart the whole read rather than returning what was collected.
                if exc.status == 410 and continue_token is not None:
                    return _RESTART_READ
                logger.warning("Strict list of %s failed: HTTP %s (%s)", plural, exc.status, _failure_category_of(exc))
                return StrictReadOutcome.error(STRICT_READ_REASON_READ_FAILED)
            except Exception as exc:
                logger.warning(
                    "Strict list of %s did not complete (%s: %s)", plural, type(exc).__name__, _failure_category_of(exc)
                )
                return StrictReadOutcome.error(STRICT_READ_REASON_READ_FAILED)

            if not isinstance(page, dict):
                return StrictReadOutcome.error(STRICT_READ_REASON_MALFORMED_RESPONSE)
            if expected_kind and (
                page.get("apiVersion") != f"{group}/{version}" or page.get("kind") != f"{expected_kind}List"
            ):
                return StrictReadOutcome.error(STRICT_READ_REASON_MALFORMED_RESPONSE)
            page_items = page.get("items")
            if not isinstance(page_items, list):
                return StrictReadOutcome.error(STRICT_READ_REASON_MALFORMED_RESPONSE)
            if any(not isinstance(item, dict) for item in page_items):
                return StrictReadOutcome.error(STRICT_READ_REASON_MALFORMED_RESPONSE)
            items.extend(page_items)

            metadata = page.get("metadata")
            if not isinstance(metadata, dict):
                return StrictReadOutcome.error(STRICT_READ_REASON_MALFORMED_RESPONSE)
            # A3.0 rule 8: page 1 establishes the snapshot, and every normal continuation
            # page must be served at that same revision or the pages are not one snapshot.
            revision = metadata.get("resourceVersion")
            if not isinstance(revision, str) or not revision:
                return StrictReadOutcome.error(STRICT_READ_REASON_MALFORMED_RESPONSE)
            if snapshot_revision is None:
                snapshot_revision = revision
            elif revision != snapshot_revision:
                return StrictReadOutcome.error(STRICT_READ_REASON_MALFORMED_RESPONSE)
            continue_token = metadata.get("continue")
            if continue_token is not None and not isinstance(continue_token, str):
                return StrictReadOutcome.error(STRICT_READ_REASON_MALFORMED_RESPONSE)
            continue_token = continue_token or None
            if continue_token is None:
                return StrictReadOutcome.from_items(items, resource_version=snapshot_revision)

        # Page budget exhausted with a continuation still outstanding.
        return StrictReadOutcome.error(STRICT_READ_REASON_INVENTORY_INCOMPLETE)

    def get_custom_resource_strict(
        self,
        group: str,
        version: str,
        plural: str,
        name: str,
        namespace: Optional[str] = None,
        request_timeout: Optional[int] = None,
    ) -> StrictReadOutcome:
        """Strictly GET one named custom resource, or fail closed.

        OBJECT_ABSENT is returned only for a 404 that followed a successful
        discovery determination that the kind is served. When ``request_timeout``
        is supplied, it bounds both discovery and the subsequent object GET and
        aborts before the object GET if discovery exhausts the caller's budget.
        Otherwise the object GET receives the remaining budget in whole seconds,
        never less than one, so it may overrun the budget by under one second;
        callers holding a deadline re-check it after the read.
        """
        self._validate_resource_inputs(namespace, name, "custom resource")

        if request_timeout is not None and request_timeout < 1:
            logger.warning(
                "Strict read of %s/%s aborted before discovery: non-positive request timeout (%ss)",
                plural,
                name,
                request_timeout,
            )
            return StrictReadOutcome.error(STRICT_READ_REASON_READ_FAILED)

        started = time.monotonic() if request_timeout is not None else None
        served = (
            self._discovery_serves(group, version, plural, request_timeout=request_timeout)
            if request_timeout is not None
            else self._discovery_serves(group, version, plural)
        )
        if served.status is not StrictReadStatus.ITEMS:
            return served

        object_timeout = request_timeout
        if request_timeout is not None and started is not None:
            elapsed = max(0.0, time.monotonic() - started)
            remaining = request_timeout - elapsed
            if remaining <= 0:
                logger.warning(
                    "Strict read of %s/%s aborted after discovery: request timeout (%ss) exhausted",
                    plural,
                    name,
                    request_timeout,
                )
                return StrictReadOutcome.error(STRICT_READ_REASON_READ_FAILED)
            object_timeout = request_timeout if elapsed < 1.0 else max(1, math.floor(remaining))

        try:
            if namespace:
                resource = _call_sdk(
                    lambda: self.custom_api.get_namespaced_custom_object(
                        group=group,
                        version=version,
                        namespace=namespace,
                        plural=plural,
                        name=name,
                        **self._request_timeout_kwargs(object_timeout),
                    )
                )
            else:
                resource = _call_sdk(
                    lambda: self.custom_api.get_cluster_custom_object(
                        group=group,
                        version=version,
                        plural=plural,
                        name=name,
                        **self._request_timeout_kwargs(object_timeout),
                    )
                )
        except ApiException as exc:
            if exc.status == 404:
                return StrictReadOutcome.object_absent(STRICT_READ_REASON_OBJECT_NOT_FOUND)
            logger.warning(
                "Strict read of %s/%s failed: HTTP %s (%s)", plural, name, exc.status, _failure_category_of(exc)
            )
            return StrictReadOutcome.error(STRICT_READ_REASON_READ_FAILED)
        except Exception as exc:
            logger.warning(
                "Strict read of %s/%s did not complete (%s: %s)",
                plural,
                name,
                type(exc).__name__,
                _failure_category_of(exc),
            )
            return StrictReadOutcome.error(STRICT_READ_REASON_READ_FAILED)

        if not isinstance(resource, dict):
            return StrictReadOutcome.error(STRICT_READ_REASON_MALFORMED_RESPONSE)
        metadata = resource.get("metadata")
        if not isinstance(metadata, dict):
            return StrictReadOutcome.error(STRICT_READ_REASON_MALFORMED_RESPONSE)
        # A3.0 rule 9: a successful named GET must carry the object's own revision.
        revision = metadata.get("resourceVersion")
        if not isinstance(revision, str) or not revision:
            return StrictReadOutcome.error(STRICT_READ_REASON_MALFORMED_RESPONSE)
        return StrictReadOutcome.from_resource(resource, resource_version=revision)

    def get_namespace_strict(self, name: str) -> StrictReadOutcome:
        """Prove one Namespace present or positively absent, or fail closed."""
        # Validated as a namespace, not as a generic resource name: the generic rule is a
        # DNS-1123 subdomain and would accept a dotted name, whose inevitable 404 would then be
        # published as a positive absence proof. `get_namespace` and `list_pods_strict` agree.
        self._validate_resource_inputs(namespace=name)
        try:
            namespace = _call_sdk(lambda: self.core_v1.read_namespace(name, **self._request_timeout_kwargs()))
        except ApiException as exc:
            if exc.status == 404:
                return StrictReadOutcome.namespace_absent(STRICT_READ_REASON_NAMESPACE_NOT_FOUND)
            logger.warning(
                "Strict read of namespaces/%s failed: HTTP %s (%s)", name, exc.status, _failure_category_of(exc)
            )
            return StrictReadOutcome.error(STRICT_READ_REASON_READ_FAILED)
        except Exception as exc:
            logger.warning(
                "Strict read of namespaces/%s did not complete (%s: %s)",
                name,
                type(exc).__name__,
                _failure_category_of(exc),
            )
            return StrictReadOutcome.error(STRICT_READ_REASON_READ_FAILED)

        metadata = getattr(namespace, "metadata", None)
        returned_name = getattr(metadata, "name", None)
        if not isinstance(returned_name, str) or returned_name != name:
            return StrictReadOutcome.error(STRICT_READ_REASON_MALFORMED_RESPONSE)
        # A3.0 rule 9: this revision becomes `resource_versions["drain_namespace"]`.
        revision = getattr(metadata, "resource_version", None)
        if not isinstance(revision, str) or not revision:
            return StrictReadOutcome.error(STRICT_READ_REASON_MALFORMED_RESPONSE)
        return StrictReadOutcome.from_resource(
            {"metadata": {"name": returned_name}},
            resource_version=revision,
        )

    def list_pods_strict(self, namespace: str, label_selector: Optional[str] = None) -> StrictReadOutcome:
        """Strictly list Pods in one namespace, or fail closed.

        A Pod LIST 404 is not zero Pods: it is resolved by a fresh named
        Namespace GET, and only a positive namespace absence is propagated.
        """
        self._validate_resource_inputs(namespace=namespace)

        for _ in range(STRICT_READ_MAX_RESTARTS + 1):
            outcome = self._drain_strict_pod_list(namespace, label_selector)
            if outcome is not _RESTART_READ:
                return outcome
        return StrictReadOutcome.error(STRICT_READ_REASON_INVENTORY_INCOMPLETE)

    def _drain_strict_pod_list(self, namespace, label_selector):
        # snapshot_revision is captured from page 1 and describes the whole read (A3.0 rule 8);
        # every normal continuation page must be served at that same revision.
        items: List[Dict[str, Any]] = []
        continue_token: Optional[str] = None
        snapshot_revision: Optional[str] = None

        for _ in range(STRICT_READ_MAX_PAGES):
            try:
                page = _call_sdk(
                    lambda: self.core_v1.list_namespaced_pod(
                        namespace=namespace,
                        label_selector=label_selector,
                        _continue=continue_token,
                        limit=STRICT_READ_PAGE_LIMIT,
                        **self._request_timeout_kwargs(),
                    )
                )
            except ApiException as exc:
                if exc.status == 410 and continue_token is not None:
                    return _RESTART_READ
                if exc.status == 404:
                    # Absence of the Pod collection is only meaningful if the
                    # namespace itself is positively absent; prove that live.
                    namespace_outcome = self.get_namespace_strict(namespace)
                    if namespace_outcome.status is StrictReadStatus.NAMESPACE_ABSENT:
                        return namespace_outcome
                    return StrictReadOutcome.error(STRICT_READ_REASON_READ_FAILED)
                logger.warning(
                    "Strict list of pods in %s failed: HTTP %s (%s)", namespace, exc.status, _failure_category_of(exc)
                )
                return StrictReadOutcome.error(STRICT_READ_REASON_READ_FAILED)
            except Exception as exc:
                logger.warning(
                    "Strict list of pods in %s did not complete (%s: %s)",
                    namespace,
                    type(exc).__name__,
                    _failure_category_of(exc),
                )
                return StrictReadOutcome.error(STRICT_READ_REASON_READ_FAILED)

            page_items = getattr(page, "items", None)
            if not isinstance(page_items, list):
                return StrictReadOutcome.error(STRICT_READ_REASON_MALFORMED_RESPONSE)
            for pod in page_items:
                converted = self._model_to_mapping(pod)
                if converted is None:
                    return StrictReadOutcome.error(STRICT_READ_REASON_MALFORMED_RESPONSE)
                items.append(converted)

            metadata = getattr(page, "metadata", None)
            if metadata is None:
                return StrictReadOutcome.error(STRICT_READ_REASON_MALFORMED_RESPONSE)
            # A3.0 rule 8, on the typed CoreV1 page shape.
            revision = getattr(metadata, "resource_version", None)
            if not isinstance(revision, str) or not revision:
                return StrictReadOutcome.error(STRICT_READ_REASON_MALFORMED_RESPONSE)
            if snapshot_revision is None:
                snapshot_revision = revision
            elif revision != snapshot_revision:
                return StrictReadOutcome.error(STRICT_READ_REASON_MALFORMED_RESPONSE)
            continue_token = getattr(metadata, "_continue", None) or None
            if continue_token is None:
                return StrictReadOutcome.from_items(items, resource_version=snapshot_revision)

        return StrictReadOutcome.error(STRICT_READ_REASON_INVENTORY_INCOMPLETE)

    @staticmethod
    def _model_to_mapping(model) -> Optional[Dict[str, Any]]:
        """Convert one client model to a mapping, or None when it is not one."""
        to_dict = getattr(model, "to_dict", None)
        if not callable(to_dict):
            return None
        converted = to_dict()
        return converted if isinstance(converted, dict) else None

    def get_deployment_strict(self, name: str, namespace: str) -> StrictReadOutcome:
        """Strictly GET one Deployment with its identity, or fail closed."""
        return self._get_apps_object_strict("read_namespaced_deployment", name, namespace)

    def get_replicaset_strict(self, name: str, namespace: str) -> StrictReadOutcome:
        """Strictly GET one ReplicaSet with its identity, or fail closed."""
        return self._get_apps_object_strict("read_namespaced_replica_set", name, namespace)

    def _get_apps_object_strict(self, reader: str, name: str, namespace: str) -> StrictReadOutcome:
        """One bounded named Apps GET, by the `AppsV1Api` reader's name, whose success always
        carries identity. The reader is named rather than passed bound so the SDK object is only
        ever reached inside `_call_sdk`."""
        self._validate_resource_inputs(namespace, name, "apps object")
        try:
            model = _call_sdk(
                lambda: getattr(self.apps_v1, reader)(name=name, namespace=namespace, **self._request_timeout_kwargs())
            )
        except ApiException as exc:
            if exc.status == 404:
                return StrictReadOutcome.object_absent(STRICT_READ_REASON_OBJECT_NOT_FOUND)
            logger.warning(
                "Strict read of %s %s/%s failed: HTTP %s (%s)",
                reader,
                namespace,
                name,
                exc.status,
                _failure_category_of(exc),
            )
            return StrictReadOutcome.error(STRICT_READ_REASON_READ_FAILED)
        except Exception as exc:
            logger.warning(
                "Strict read of %s %s/%s did not complete (%s: %s)",
                reader,
                namespace,
                name,
                type(exc).__name__,
                _failure_category_of(exc),
            )
            return StrictReadOutcome.error(STRICT_READ_REASON_READ_FAILED)

        resource = self._model_to_mapping(model)
        if resource is None:
            return StrictReadOutcome.error(STRICT_READ_REASON_MALFORMED_RESPONSE)
        metadata = resource.get("metadata")
        if not isinstance(metadata, dict):
            return StrictReadOutcome.error(STRICT_READ_REASON_MALFORMED_RESPONSE)
        if metadata.get("name") != name or metadata.get("namespace") != namespace:
            return StrictReadOutcome.error(STRICT_READ_REASON_MALFORMED_RESPONSE)
        uid = metadata.get("uid")
        if not isinstance(uid, str) or not uid:
            return StrictReadOutcome.error(STRICT_READ_REASON_MALFORMED_RESPONSE)
        # A3.0 rule 9. The client model's snake_case key is the revision on this shape;
        # the Deployment case becomes `resource_versions["operator_deployment"]`.
        revision = metadata.get("resource_version")
        if not isinstance(revision, str) or not revision:
            return StrictReadOutcome.error(STRICT_READ_REASON_MALFORMED_RESPONSE)
        return StrictReadOutcome.from_resource(resource, resource_version=revision)

    @retry_api_call
    def patch_custom_resource(
        self,
        group: str,
        version: str,
        plural: str,
        name: str,
        patch: Dict[str, Any],
        namespace: Optional[str] = None,
    ) -> Dict:
        """
        Patch a custom resource.

        Args:
            group: API group
            version: API version
            plural: Resource plural
            name: Resource name
            patch: Patch dict
            namespace: Namespace (None for cluster-scoped)

        Returns:
            Patched resource dict

        Raises:
            ValidationError: If resource name or namespace is invalid
        """
        self._validate_resource_inputs(namespace, name, "custom resource")

        if self.dry_run:
            logger.info("[DRY-RUN] Would patch %s/%s with: %s", plural, name, patch)
            return {}

        logger.debug(
            "KUBE_CLIENT patch_custom_resource: group=%s, version=%s, " "plural=%s, name=%s, namespace=%s, patch=%s",
            group,
            version,
            plural,
            name,
            namespace,
            patch,
        )

        try:
            if namespace:
                logger.debug("KUBE_CLIENT: Calling patch_namespaced_custom_object...")
                result = _call_sdk(
                    lambda: self.custom_api.patch_namespaced_custom_object(
                        group=group,
                        version=version,
                        namespace=namespace,
                        plural=plural,
                        name=name,
                        body=patch,
                        **self._request_timeout_kwargs(),
                    ),
                    malformed_body=True,
                )
                logger.debug("KUBE_CLIENT: patch_namespaced_custom_object returned successfully")
            else:
                logger.debug("KUBE_CLIENT: Calling patch_cluster_custom_object...")
                result = _call_sdk(
                    lambda: self.custom_api.patch_cluster_custom_object(
                        group=group,
                        version=version,
                        plural=plural,
                        name=name,
                        body=patch,
                        **self._request_timeout_kwargs(),
                    ),
                    malformed_body=True,
                )
                logger.debug("KUBE_CLIENT: patch_cluster_custom_object returned successfully")

            result = _json_object(result)
            # A count only: the keys are the response's own text (#283).
            logger.debug("KUBE_CLIENT: Patch result has %d top-level keys", len(result))
            return result
        except ApiException as e:
            if is_retryable_error(e):
                raise
            logger.error("Failed to patch %s/%s: HTTP %s", plural, name, e.status)
            raise
        except Exception as e:
            # Type only: a response failure's message can quote the body or a header (#283).
            logger.error("KUBE_CLIENT: Unexpected exception during patch: %s", type(e).__name__)
            raise

    def json_patch_custom_resource_guarded(
        self,
        name: str,
        *,
        namespace: str,
        uid: str,
        resource_version: str,
        expected_managed_clusters_backup_name: str,
        replacement_managed_clusters_backup_name: str,
        timeout_seconds: Optional[int] = None,
    ) -> Dict[str, Any]:
        """Replace a Restore's veleroManagedClustersBackupName under a server-enforced guard.

        Submits one RFC 6902 JSON Patch (`application/json-patch+json`) to the ACM Restore
        whose `test` operations bind the exact UID, resourceVersion and raw current
        ManagedClusters backup value before the `replace`; see `build_guarded_restore_patch`.
        The generated CustomObjectsApi PATCH hard-codes merge patch, so this sends the request
        through the same per-instance ApiClient. Nothing else is mutated and the generic
        merge-patch helper is untouched.

        This method is deliberately undecorated and makes exactly one request: a failed test
        or a conflict means the live object is not the proved one, and a retry must start
        again from a fresh strict read, never repeat this request or fall back to merge patch.
        A timeout is not acceptance, whether it strikes the request or the later read of the
        response body. Acceptance is verified only when the decoded response carries the
        proved `metadata.uid` and a non-empty `metadata.resourceVersion`; only then is its
        positive integer `generation` published, and an omitted generation is reported as None
        with `generation_reported` False, never inferred. A 2xx whose identity is malformed, or
        whose generation is present but not a positive integer, is `malformed_response` with
        `accepted` False, `changed` False and no identity or generation evidence;
        `http_accepted` records that the server answered 2xx.

        In dry-run no request is made; `would_change` carries the prediction and `changed`
        stays False.

        Returns:
            dict with `accepted`, `http_accepted`, `changed`, `would_change`, `conflict`,
            `dry_run`, `reason` (`ok`, `predicted`, `precondition_failed`, `not_found`,
            `unverifiable` or `malformed_response`), `uid`, `resource_version`, `generation`
            and `generation_reported`. No response body or exception text is included.

        Raises:
            ValidationError: invalid name/namespace, empty identity or raw value, a
                whitespace-padded uid or resourceVersion, or a replacement other than `latest`.
        """
        if not isinstance(namespace, str) or not namespace:
            raise ValidationError(f"A namespace is required to patch {RESTORE_PLURAL}/{name}.")
        self._validate_resource_inputs(namespace, name, "custom resource")
        patch_ops = build_guarded_restore_patch(
            uid=uid,
            resource_version=resource_version,
            expected_managed_clusters_backup_name=expected_managed_clusters_backup_name,
            replacement_managed_clusters_backup_name=replacement_managed_clusters_backup_name,
        )
        would_change = expected_managed_clusters_backup_name != replacement_managed_clusters_backup_name
        result = self._guarded_restore_result()
        result.update(generation=None, generation_reported=False)

        if self.dry_run:
            logger.info("[DRY-RUN] Would apply the guarded JSON Patch to %s/%s", RESTORE_PLURAL, name)
            result.update(would_change=would_change, reason="predicted")
            return result

        try:
            # The body is read inside this boundary: a failure reading it leaves the outcome
            # unknown, so it must land before any acceptance.
            body = self._request_bytes(
                "PATCH",
                "/apis/{group}/{version}/namespaces/{namespace}/{plural}/{name}",
                path_params={
                    "group": CLUSTER_BACKUP_API_GROUP,
                    "version": CLUSTER_BACKUP_API_VERSION,
                    "namespace": namespace,
                    "plural": RESTORE_PLURAL,
                    "name": name,
                },
                header_params={"Content-Type": GUARDED_PATCH_CONTENT_TYPE, "Accept": "application/json"},
                body=patch_ops,
                timeout=(timeout_seconds if timeout_seconds is not None else self.request_timeout),
            )
        except ApiException as exc:
            # Status only: API error bodies echo request content.
            if exc.status in GUARDED_PATCH_CONFLICT_STATUSES:
                logger.warning(
                    "Guarded JSON Patch of %s/%s rejected with HTTP %s: the live object is not the proved one",
                    RESTORE_PLURAL,
                    name,
                    exc.status,
                )
                result.update(conflict=True, reason="precondition_failed")
            elif exc.status == 404:
                result["reason"] = "not_found"
            else:
                logger.error(
                    "Guarded JSON Patch of %s/%s failed with HTTP %s (%s)",
                    RESTORE_PLURAL,
                    name,
                    exc.status,
                    _failure_category_of(exc),
                )
            return result
        except Exception as exc:
            logger.error(
                "Guarded JSON Patch of %s/%s did not complete (%s: %s); it is not accepted",
                RESTORE_PLURAL,
                name,
                type(exc).__name__,
                _failure_category_of(exc),
            )
            return result

        result.update(http_accepted=True, reason="malformed_response")
        try:
            response = json.loads(body.decode("utf-8"), parse_constant=_reject_json_constant)
        except Exception:
            return result
        metadata = response.get("metadata") if isinstance(response, dict) else None
        if not isinstance(metadata, dict):
            return result
        response_revision = metadata.get("resourceVersion")
        # Identity first: a generation is evidence only for the proved object (C §5.1).
        if metadata.get("uid") != uid or not _is_response_identity(response_revision):
            return result
        # Only an omitted generation falls back to the strict re-read (C §5.1); a present
        # invalid one is a malformed response (J §1b).
        if "generation" in metadata and not _is_generation(metadata["generation"]):
            return result
        result.update(accepted=True, changed=would_change, reason="ok", uid=uid, resource_version=response_revision)
        if "generation" in metadata:
            result.update(generation=metadata["generation"], generation_reported=True)
        return result

    def _guarded_restore_result(self) -> Dict[str, Any]:
        """The result shape shared by the guarded Restore patch and delete."""
        return {
            "accepted": False,
            "http_accepted": False,
            "changed": False,
            "would_change": False,
            "conflict": False,
            "dry_run": self.dry_run,
            "reason": "unverifiable",
            "uid": None,
            "resource_version": None,
        }

    def delete_restore_guarded(
        self,
        name: str,
        *,
        namespace: str,
        uid: str,
        resource_version: str,
        timeout_seconds: Optional[int] = None,
    ) -> Dict[str, Any]:
        """Delete an ACM Restore only while it is the proved UID at the proved resourceVersion.

        Sends one DELETE whose DeleteOptions carry both preconditions, through the same
        transport adapter as the guarded PATCH and CREATE, and maps its outcome to the
        guarded-mutation result shape (see `json_patch_custom_resource_guarded`), without
        `generation`. The body is read raw: the generated clients decode a DELETE body for a
        200 only, and a 202 is as much an accepted delete. A 409/412 is
        `precondition_failed` with `conflict` True, a 404 is `not_found`, a 2xx whose body is
        not a decodable JSON object is `malformed_response` with `accepted` False, and anything
        else, including a timeout, is `unverifiable`. Nothing is retried and no exception text is
        returned. In dry-run no request is made: the result is a prediction.

        Raises:
            ValidationError: invalid name/namespace, or an empty or whitespace-padded uid or
                resourceVersion.
        """
        if not isinstance(namespace, str) or not namespace:
            raise ValidationError(f"A namespace is required to delete {RESTORE_PLURAL}/{name}.")
        self._validate_resource_inputs(namespace, name, "custom resource")
        for field, value in (("uid", uid), ("resource_version", resource_version)):
            if not isinstance(value, str) or not value:
                raise ValidationError(f"A non-empty {field} is required for a guarded Restore delete.")
        _require_unpadded_identity(uid, resource_version, "delete")
        result = self._guarded_restore_result()

        if self.dry_run:
            logger.info("[DRY-RUN] Would delete %s/%s under its UID and resourceVersion", RESTORE_PLURAL, name)
            result.update(would_change=True, reason="predicted")
            return result

        try:
            # The body is read inside this boundary: a failure reading it leaves the outcome unknown.
            raw = self._request_bytes(
                "DELETE",
                "/apis/{group}/{version}/namespaces/{namespace}/{plural}/{name}",
                path_params={
                    "group": CLUSTER_BACKUP_API_GROUP,
                    "version": CLUSTER_BACKUP_API_VERSION,
                    "namespace": namespace,
                    "plural": RESTORE_PLURAL,
                    "name": name,
                },
                header_params={"Content-Type": "application/json", "Accept": "application/json"},
                body={
                    "apiVersion": "v1",
                    "kind": "DeleteOptions",
                    "preconditions": {"uid": uid, "resourceVersion": resource_version},
                },
                timeout=(timeout_seconds if timeout_seconds is not None else self.request_timeout),
            )
        except ApiException as exc:
            # Status only: API error bodies echo request content.
            if exc.status in (409, 412):
                logger.warning(
                    "Guarded delete of %s/%s rejected: the live object is not the proved one", RESTORE_PLURAL, name
                )
                result.update(conflict=True, reason="precondition_failed")
            elif exc.status == 404:
                result["reason"] = "not_found"
            else:
                logger.error(
                    "Guarded delete of %s/%s failed with HTTP %s (%s)",
                    RESTORE_PLURAL,
                    name,
                    exc.status,
                    _failure_category_of(exc),
                )
            return result
        except Exception as exc:
            logger.error(
                "Guarded delete of %s/%s did not complete (%s: %s); it is not accepted",
                RESTORE_PLURAL,
                name,
                type(exc).__name__,
                _failure_category_of(exc),
            )
            return result

        try:
            response = json.loads(raw.decode("utf-8"), parse_constant=_reject_json_constant)
        except Exception:
            response = None
        if not isinstance(response, dict):
            logger.error(
                "Guarded delete of %s/%s was answered 2xx with a malformed body; it is not accepted",
                RESTORE_PLURAL,
                name,
            )
            result.update(http_accepted=True, reason="malformed_response")
            return result

        result.update(
            accepted=True,
            http_accepted=True,
            changed=True,
            reason="ok",
            uid=uid,
            resource_version=resource_version,
        )
        return result

    def create_restore_guarded(
        self, body: Dict[str, Any], *, namespace: str, timeout_seconds: Optional[int] = None
    ) -> Dict[str, Any]:
        """Create an ACM Restore with exactly one request; see `create_custom_resource_guarded`."""
        return self.create_custom_resource_guarded(
            body, plural=RESTORE_PLURAL, namespace=namespace, timeout_seconds=timeout_seconds
        )

    def create_custom_resource_guarded(
        self, body: Dict[str, Any], *, plural: str, namespace: str, timeout_seconds: Optional[int] = None
    ) -> Dict[str, Any]:
        """Create one cluster-backup custom resource (`plural` in cluster.open-cluster-management.io/v1beta1,
        a Restore or a BackupSchedule) with exactly one request and no inferred acceptance.

        Unlike `create_custom_resource`, nothing is retried and a 409 is never reconciled by
        re-reading the object: the create is accepted only when the 2xx response names the
        requested object with a non-empty `metadata.uid` and `metadata.resourceVersion`. A
        409 is `already_exists` with `conflict` True; a timeout or any other failure is
        `unverifiable`. A 2xx whose body is not a decodable JSON object is
        `malformed_response`, never acceptance. The positive integer `generation` is published
        only from an accepted response, with `generation_reported` False when it is omitted; a
        present invalid one is `malformed_response`. Callers still owe a
        strict post-create read. In dry-run no request is made and the result is a
        prediction. Returns the guarded-mutation result shape of
        `json_patch_custom_resource_guarded`; no body or exception text is included.

        Raises:
            ValidationError: invalid name or namespace.
        """
        metadata = body.get("metadata") if isinstance(body, dict) else None
        name = metadata.get("name") if isinstance(metadata, dict) else None
        if plural not in (RESTORE_PLURAL, BACKUP_SCHEDULE_PLURAL):
            raise ValidationError(f"A guarded create supports only {RESTORE_PLURAL} and {BACKUP_SCHEDULE_PLURAL}.")
        if not isinstance(namespace, str) or not namespace:
            raise ValidationError(f"A namespace is required to create {plural}/{name}.")
        self._validate_resource_inputs(namespace, name, "custom resource")
        result = self._guarded_restore_result()
        result.update(generation=None, generation_reported=False)

        if self.dry_run:
            logger.info("[DRY-RUN] Would create %s/%s", plural, name)
            result.update(would_change=True, reason="predicted")
            return result

        try:
            # The raw body is read inside this boundary and decoded here, as for the guarded
            # PATCH: a failure reading it leaves the outcome unknown, and an undecodable 2xx
            # is classified the same way on every client version.
            raw = self._request_bytes(
                "POST",
                "/apis/{group}/{version}/namespaces/{namespace}/{plural}",
                path_params={
                    "group": CLUSTER_BACKUP_API_GROUP,
                    "version": CLUSTER_BACKUP_API_VERSION,
                    "namespace": namespace,
                    "plural": plural,
                },
                header_params={"Content-Type": "application/json", "Accept": "application/json"},
                body=body,
                timeout=(timeout_seconds if timeout_seconds is not None else self.request_timeout),
            )
        except ApiException as exc:
            if exc.status == 409:
                logger.warning("Create of %s/%s rejected: the name is already taken", plural, name)
                result.update(conflict=True, reason="already_exists")
            else:
                logger.error(
                    "Create of %s/%s failed with HTTP %s (%s)",
                    plural,
                    name,
                    exc.status,
                    _failure_category_of(exc),
                )
            return result
        except Exception as exc:
            logger.error(
                "Create of %s/%s did not complete (%s: %s); it is not accepted",
                plural,
                name,
                type(exc).__name__,
                _failure_category_of(exc),
            )
            return result

        result.update(http_accepted=True, reason="malformed_response")
        try:
            created = json.loads(raw.decode("utf-8"), parse_constant=_reject_json_constant)
        except Exception:
            return result
        created_metadata = created.get("metadata") if isinstance(created, dict) else None
        if not isinstance(created_metadata, dict) or created_metadata.get("name") != name:
            return result
        uid = created_metadata.get("uid")
        revision = created_metadata.get("resourceVersion")
        if not _is_response_identity(uid) or not _is_response_identity(revision):
            return result
        if "generation" in created_metadata and not _is_generation(created_metadata["generation"]):
            return result
        result.update(accepted=True, changed=True, reason="ok", uid=uid, resource_version=revision)
        if "generation" in created_metadata:
            result.update(generation=created_metadata["generation"], generation_reported=True)
        return result

    def api_resource_served(self, group: str, version: str, resource_name: str) -> StrictReadOutcome:
        """Strictly determine whether discovery lists `resource_name` (a kind or `plural/subresource`).

        ITEMS when listed, CRD_ABSENT when a valid discovery document for the group/version
        omits it, ERROR when discovery cannot be verified. A CRD publishes
        `<plural>/status` only while its status subresource is enabled.
        """
        return self._discovery_serves(group, version, resource_name)

    def create_custom_resource(
        self,
        group: str,
        version: str,
        plural: str,
        body: Dict[str, Any],
        namespace: Optional[str] = None,
    ) -> Dict:
        """Create a custom resource.

        Args:
            group: API group
            version: API version
            plural: Resource plural
            body: Resource body dict
            namespace: Namespace (None for cluster-scoped)

        Returns:
            Created resource dict

        Raises:
            ValidationError: If resource name or namespace is invalid
        """
        resource_name = body.get("metadata", {}).get("name")
        self._validate_resource_inputs(namespace, resource_name, "custom resource")

        if self.dry_run:
            logger.info(
                "[DRY-RUN] Would create %s: %s",
                plural,
                body.get("metadata", {}).get("name"),
            )
            return body

        if resource_name:
            create_once = retry_api_call(self._create_custom_resource_once)
            return create_once(group, version, plural, body, namespace, resource_name)

        return self._create_custom_resource_once(group, version, plural, body, namespace, resource_name)

    def _create_custom_resource_once(
        self,
        group: str,
        version: str,
        plural: str,
        body: Dict[str, Any],
        namespace: Optional[str],
        resource_name: Optional[str],
    ) -> Dict:
        """Create a custom resource once, reconciling named 409 conflicts."""
        try:
            if namespace:
                result = _call_sdk(
                    lambda: self.custom_api.create_namespaced_custom_object(
                        group=group,
                        version=version,
                        namespace=namespace,
                        plural=plural,
                        body=body,
                        **self._request_timeout_kwargs(),
                    ),
                    malformed_body=True,
                )
            else:
                result = _call_sdk(
                    lambda: self.custom_api.create_cluster_custom_object(
                        group=group,
                        version=version,
                        plural=plural,
                        body=body,
                        **self._request_timeout_kwargs(),
                    ),
                    malformed_body=True,
                )
            return _json_object(result)
        except ApiException as e:
            if e.status == 409:
                if not resource_name:
                    logger.error(
                        "409 on create %s but resource has no name; cannot reread to reconcile conflict",
                        plural,
                    )
                    raise
                # The create may have succeeded server-side but timed out client-side,
                # or another actor created the resource concurrently. Re-read to decide.
                existing = self._get_custom_resource_raw(
                    group=group,
                    version=version,
                    plural=plural,
                    name=resource_name,
                    namespace=namespace,
                )
                if existing:
                    if _create_result_matches_requested_body(existing, body):
                        logger.debug(
                            "409 on create %s/%s: reread object matches requested body, treating as success",
                            plural,
                            resource_name,
                        )
                        return existing
                    logger.error(
                        "409 on create %s/%s: existing resource conflicts with requested body",
                        plural,
                        resource_name,
                    )
                    raise
                # 409 but resource not found on re-read: conflict could not be reconciled.
                logger.error(
                    "409 on create %s/%s but resource not found on re-read; conflict could not be reconciled",
                    plural,
                    resource_name,
                )
                raise
            if is_retryable_error(e):
                raise
            logger.error("Failed to create %s: HTTP %s", plural, e.status)
            raise

    def delete_custom_resource_preconditioned(
        self,
        group: str,
        version: str,
        plural: str,
        name: str,
        *,
        uid: str,
        resource_version: Optional[str] = None,
        namespace: Optional[str] = None,
        timeout_seconds: Optional[int] = None,
    ) -> None:
        """Delete a custom resource only if it is still the object identified by ``uid``.

        The preconditions travel in the delete body, so the API server evaluates them
        atomically with the deletion. A name-only delete cannot do this: between the
        read that established identity and the delete, the name may come to refer to a
        different object.

        ``uid`` is required and keyword-only. ``resource_version`` is optional so a
        later caller can add it without a second primitive; R4-03 callers pass UID only.

        This method is deliberately undecorated. ``@api_call(not_found_value=True)``
        would convert the 404 into a ``True`` return, making an accepted delete and an
        already-absent object indistinguishable -- exactly the ambiguity this primitive
        exists to remove.

        Raises:
            ValidationError: name/namespace invalid, or ``uid`` empty.
            FatalError: the client is in dry-run mode.
            PreconditionConflict: 409/412 -- the live object is not the proven one.
            TargetDisappeared: 404 -- absent at delete time; verify, do not assume.
            ApiException: anything else, unchanged.
        """
        self._validate_resource_inputs(namespace, name, "custom resource")
        if not isinstance(uid, str) or not uid.strip():
            raise ValidationError(
                f"A non-empty uid is required to delete {plural}/{name}: "
                "an unconditional delete is not an acceptable fallback."
            )

        if self.dry_run:
            # Deliberately louder than delete_custom_resource's would-delete log: a
            # preview must never reach a delete primitive at all. PR C's callers
            # branch before this point, so arriving here is a bug, not a preview.
            raise FatalError(
                f"Refusing to reach the preconditioned delete primitive for {plural}/{name} "
                "in dry-run mode: callers must branch before any delete primitive."
            )

        preconditions = client.V1Preconditions(uid=uid.strip())
        if resource_version is not None:
            preconditions.resource_version = resource_version
        body = client.V1DeleteOptions(preconditions=preconditions)

        kwargs: Dict[str, Any] = {"body": body}
        if timeout_seconds is not None:
            kwargs["_request_timeout"] = timeout_seconds

        try:
            if namespace:
                _call_sdk(
                    lambda: self.custom_api.delete_namespaced_custom_object(
                        group=group,
                        version=version,
                        namespace=namespace,
                        plural=plural,
                        name=name,
                        **kwargs,
                    )
                )
            else:
                _call_sdk(
                    lambda: self.custom_api.delete_cluster_custom_object(
                        group=group, version=version, plural=plural, name=name, **kwargs
                    )
                )
        except ApiException as exc:
            if exc.status in (409, 412):
                raise PreconditionConflict(
                    f"Refusing to delete {plural}/{name}: it is no longer the object with uid {uid}. "
                    "Re-prove identity from a fresh read; do not retry without the precondition."
                ) from exc
            if exc.status == 404:
                raise TargetDisappeared(
                    f"{plural}/{name} was already absent at delete time. "
                    "Verify absence live rather than recording this as an accepted delete."
                ) from exc
            raise

    @api_call(not_found_value=True, resource_desc="delete custom resource")
    def delete_custom_resource(
        self,
        group: str,
        version: str,
        plural: str,
        name: str,
        namespace: Optional[str] = None,
        timeout_seconds: Optional[int] = None,
        *,
        return_false_on_not_found: bool = False,
    ) -> bool:
        """Delete a custom resource.

        Args:
            group: API group
            version: API version
            plural: Resource plural
            name: Resource name
            namespace: Namespace (None for cluster-scoped)
            timeout_seconds: Request timeout in seconds. If None, uses client default.
                           Prevents hanging on stuck API calls.
            return_false_on_not_found: When True, return False if the server reports
                           404 Not Found instead of mapping 404 to True.

        Returns:
            True if deleted (or already absent when return_false_on_not_found is False),
            False when return_false_on_not_found is True and the resource returned 404.

        Raises:
            ValidationError: If resource name or namespace is invalid
        """
        self._validate_resource_inputs(namespace, name, "custom resource")

        if self.dry_run:
            logger.info("[DRY-RUN] Would delete %s/%s", plural, name)
            return True

        # Build optional kwargs for timeout
        kwargs: Dict[str, Any] = {}
        if timeout_seconds is not None:
            kwargs["_request_timeout"] = timeout_seconds

        try:
            if namespace:
                _call_sdk(
                    lambda: self.custom_api.delete_namespaced_custom_object(
                        group=group,
                        version=version,
                        namespace=namespace,
                        plural=plural,
                        name=name,
                        **kwargs,
                    )
                )
            else:
                _call_sdk(
                    lambda: self.custom_api.delete_cluster_custom_object(
                        group=group, version=version, plural=plural, name=name, **kwargs
                    )
                )
        except ApiException as exc:
            if exc.status == 404 and return_false_on_not_found:
                return False
            raise
        return True

    def list_managed_clusters(self) -> List[Dict]:
        """List all ManagedCluster resources."""
        return self.list_custom_resources(
            group=MANAGED_CLUSTER_API_GROUP,
            version=MANAGED_CLUSTER_API_VERSION,
            plural=MANAGED_CLUSTER_PLURAL,
        )

    def list_managed_clusters_strict(self) -> StrictReadOutcome:
        """Strictly list ManagedCluster resources, or fail closed.

        Preserves the shared strict-list algebra: a positively empty inventory is
        ``ITEMS`` with ``[]``; discovery/authorization/transport failures are never
        reported as empty.
        """
        return self.list_custom_resources_strict(
            group=MANAGED_CLUSTER_API_GROUP,
            version=MANAGED_CLUSTER_API_VERSION,
            plural=MANAGED_CLUSTER_PLURAL,
        )

    def patch_managed_cluster(self, name: str, patch: Dict[str, Any]) -> Dict:
        """Patch a ManagedCluster resource."""
        return self.patch_custom_resource(
            group=MANAGED_CLUSTER_API_GROUP,
            version=MANAGED_CLUSTER_API_VERSION,
            plural=MANAGED_CLUSTER_PLURAL,
            name=name,
            patch=patch,
        )

    @api_call(not_found_value=None, resource_desc="get deployment")
    def get_deployment(self, name: str, namespace: str) -> Optional[Dict]:
        """Get a deployment by name.

        Args:
            name: Deployment name
            namespace: Namespace name

        Returns:
            Deployment dict or None if not found

        Raises:
            ValidationError: If deployment name or namespace is invalid
        """
        self._validate_resource_inputs(namespace, name, "deployment")

        return _call_sdk(
            lambda: self.apps_v1.read_namespaced_deployment(
                name=name,
                namespace=namespace,
                **self._request_timeout_kwargs(),
            ).to_dict()
        )

    @api_call(not_found_value=None, resource_desc="get statefulset")
    def get_statefulset(self, name: str, namespace: str) -> Optional[Dict]:
        """Get a statefulset by name.

        Args:
            name: StatefulSet name
            namespace: Namespace name

        Returns:
            StatefulSet dict or None if not found

        Raises:
            ValidationError: If statefulset name or namespace is invalid
        """
        self._validate_resource_inputs(namespace, name, "statefulset")

        return _call_sdk(
            lambda: self.apps_v1.read_namespaced_stateful_set(
                name=name,
                namespace=namespace,
                **self._request_timeout_kwargs(),
            ).to_dict()
        )

    @retry_api_call
    def scale_deployment(self, name: str, namespace: str, replicas: int) -> Dict:
        """Scale a deployment.

        Args:
            name: Deployment name
            namespace: Namespace name
            replicas: Number of replicas

        Returns:
            Scaled deployment dict

        Raises:
            ValidationError: If deployment name or namespace is invalid
        """
        self._validate_resource_inputs(namespace, name, "deployment")

        if self.dry_run:
            logger.info(
                "[DRY-RUN] Would scale deployment %s/%s to %s replicas",
                namespace,
                name,
                replicas,
            )
            return {}

        try:
            body = {"spec": {"replicas": replicas}}
            return _call_sdk(
                lambda: self.apps_v1.patch_namespaced_deployment(
                    name=name,
                    namespace=namespace,
                    body=body,
                    **self._request_timeout_kwargs(),
                ).to_dict()
            )
        except ApiException as e:
            if is_retryable_error(e):
                raise
            logger.error("Failed to scale deployment %s/%s: HTTP %s", namespace, name, e.status)
            raise

    @retry_api_call
    def scale_statefulset(self, name: str, namespace: str, replicas: int) -> Dict:
        """Scale a statefulset.

        Args:
            name: StatefulSet name
            namespace: Namespace name
            replicas: Number of replicas

        Returns:
            Scaled StatefulSet dict

        Raises:
            ValidationError: If StatefulSet name or namespace is invalid
        """
        self._validate_resource_inputs(namespace, name, "statefulset")

        if self.dry_run:
            logger.info(
                "[DRY-RUN] Would scale statefulset %s/%s to %s replicas",
                namespace,
                name,
                replicas,
            )
            return {}

        try:
            body = {"spec": {"replicas": replicas}}
            return _call_sdk(
                lambda: self.apps_v1.patch_namespaced_stateful_set_scale(
                    name=name,
                    namespace=namespace,
                    body=body,
                    **self._request_timeout_kwargs(),
                ).to_dict()
            )
        except ApiException as e:
            if is_retryable_error(e):
                raise
            logger.error("Failed to scale statefulset %s/%s: HTTP %s", namespace, name, e.status)
            raise

    @retry_api_call
    def rollout_restart_deployment(self, name: str, namespace: str) -> Dict:
        """Restart a deployment by updating restart annotation.

        Args:
            name: Deployment name
            namespace: Namespace name

        Returns:
            Restarted deployment dict

        Raises:
            ValidationError: If deployment name or namespace is invalid
        """
        self._validate_resource_inputs(namespace, name, "deployment")

        if self.dry_run:
            logger.info("[DRY-RUN] Would restart deployment %s/%s", namespace, name)
            return {}

        try:
            now = time.strftime("%Y%m%d%H%M%S")
            body = {"spec": {"template": {"metadata": {"annotations": {"kubectl.kubernetes.io/restartedAt": now}}}}}
            return _call_sdk(
                lambda: self.apps_v1.patch_namespaced_deployment(
                    name=name,
                    namespace=namespace,
                    body=body,
                    **self._request_timeout_kwargs(),
                ).to_dict()
            )
        except ApiException as e:
            if is_retryable_error(e):
                raise
            logger.error("Failed to restart deployment %s/%s: HTTP %s", namespace, name, e.status)
            raise

    def _list_pods_once(
        self,
        namespace: str,
        label_selector: Optional[str] = None,
        request_timeout: Optional[int] = None,
    ) -> List[Dict]:
        """List pods in a namespace with a single Kubernetes API call.

        This helper intentionally performs no retry handling so callers with
        their own deadline budgeting logic can control retry pacing explicitly.
        """
        self._validate_resource_inputs(namespace=namespace)
        if label_selector is not None:
            # Basic validation - only check for non-empty string
            # Full label selector validation is complex (supports =, ==, !=, in, notin, exists, !exists)
            # and includes keys with prefixes like 'app.kubernetes.io/name'
            # Let the Kubernetes API validate the selector and return appropriate errors
            if not label_selector.strip():
                raise ValidationError("Label selector cannot be empty or whitespace-only")

        kwargs: Dict[str, Any] = {
            "namespace": namespace,
            "label_selector": label_selector,
            **self._request_timeout_kwargs(request_timeout),
        }

        def list_pods() -> List[Dict]:
            result = self.core_v1.list_namespaced_pod(**kwargs)
            return [pod.to_dict() for pod in (result.items or [])]

        return _call_sdk(list_pods)

    @api_call(not_found_value=[], log_on_error=False)
    def get_pods(
        self,
        namespace: str,
        label_selector: Optional[str] = None,
        request_timeout: Optional[int] = None,
    ) -> List[Dict]:
        """List pods in a namespace.

        Args:
            namespace: Namespace name
            label_selector: Optional label selector
            request_timeout: Optional per-call request timeout in seconds

        Returns:
            List of pod dicts

        Raises:
            ValidationError: If namespace is invalid
        """
        return self._list_pods_once(namespace, label_selector, request_timeout)

    def list_pods(
        self,
        namespace: str,
        label_selector: Optional[str] = None,
    ) -> List[Dict]:
        """Backward compatible alias for get_pods."""
        return self.get_pods(namespace, label_selector)

    @api_call(not_found_value="", log_on_error=False, resource_desc="get pod logs")
    def get_pod_logs(
        self,
        name: str,
        namespace: str,
        container: Optional[str] = None,
        tail_lines: Optional[int] = None,
    ) -> str:
        """Retrieve logs for a pod.

        Args:
            name: Pod name
            namespace: Namespace name
            container: Optional container name
            tail_lines: Optional number of lines from the end of the logs

        Returns:
            Log content string (empty if not found)
        """
        self._validate_resource_inputs(namespace, name, "pod")

        if self.dry_run:
            logger.info("[DRY-RUN] Would read logs for pod %s/%s", namespace, name)
            return ""

        kwargs: Dict[str, Any] = {}
        if container:
            kwargs["container"] = container
        if tail_lines is not None:
            # Validate tail_lines to fail fast with clear, actionable errors
            try:
                tail_lines_int = int(tail_lines)
            except (TypeError, ValueError) as exc:
                raise ValidationError("tail_lines must be a non-negative integer") from exc
            if tail_lines_int < 0:
                raise ValidationError("tail_lines must be a non-negative integer")
            kwargs["tail_lines"] = tail_lines_int

        kwargs.update(self._request_timeout_kwargs())
        return _call_sdk(lambda: self.core_v1.read_namespaced_pod_log(name=name, namespace=namespace, **kwargs)) or ""

    def wait_for_pods_ready(
        self,
        namespace: str,
        label_selector: str,
        timeout: int = 300,
        expected_count: Optional[int] = None,
    ) -> bool:
        """
        Wait for pods to be ready.

        Args:
            namespace: Namespace
            label_selector: Label selector
            timeout: Timeout in seconds
            expected_count: Expected number of ready pods

        Returns:
            True if pods are ready within timeout
        """
        start_time = time.time()
        poll_interval = 5

        def sleep_remaining_budget() -> None:
            sleep_time = min(poll_interval, max(0.0, timeout - (time.time() - start_time)))
            if sleep_time > 0:
                time.sleep(sleep_time)

        while time.time() - start_time < timeout:
            elapsed = time.time() - start_time
            remaining_budget = timeout - elapsed
            if remaining_budget <= 0:
                break

            try:
                pods = self._list_pods_once(
                    namespace,
                    label_selector,
                    request_timeout=max(1, int(remaining_budget)),
                )
            except ApiException as exc:
                if exc.status == 404:
                    pods = []
                elif is_retryable_error(exc):
                    logger.debug("Transient error while listing pods in %s: HTTP %s", namespace, exc.status)
                    sleep_remaining_budget()
                    continue
                else:
                    raise
            except Exception as exc:
                if is_retryable_error(exc):
                    logger.debug(
                        "Transient error while listing pods in %s: %s (%s)",
                        namespace,
                        type(exc).__name__,
                        _failure_category_of(exc),
                    )
                    sleep_remaining_budget()
                    continue
                raise

            if expected_count is not None and len(pods) < expected_count:
                logger.debug("Waiting for %s pods, found %s", expected_count, len(pods))
                sleep_remaining_budget()
                continue

            if expected_count == 0:
                if len(pods) == 0:
                    logger.info("No pods expected in %s and none found", namespace)
                    return True
                logger.debug("Waiting for zero pods in %s, found %s", namespace, len(pods))
                sleep_remaining_budget()
                continue

            ready_count = 0
            for pod in pods:
                conditions = (pod.get("status") or {}).get("conditions") or []
                for condition in conditions:
                    if (
                        isinstance(condition, dict)
                        and condition.get("type") == "Ready"
                        and condition.get("status") == "True"
                    ):
                        ready_count += 1
                        break

            if expected_count is None:
                if pods and ready_count == len(pods):
                    logger.info("All %s pods ready in %s", ready_count, namespace)
                    return True
            else:
                if ready_count >= expected_count:
                    logger.info(
                        "Got %s/%s ready pods in %s (total pods: %s)",
                        ready_count,
                        expected_count,
                        namespace,
                        len(pods),
                    )
                    return True

            logger.debug("%s/%s pods ready in %s", ready_count, len(pods), namespace)
            sleep_remaining_budget()

        logger.error("Timeout waiting for pods in %s", namespace)
        return False
