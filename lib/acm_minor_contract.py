"""#418: one hub's live ACM minor and its pinned controller contract, decided fail closed.

Activation (modules/activation.Activation._live_acm_minor) refuses a destination hub
whose minor has no pinned controller contract. This decision lets the earlier writers
refuse the same hub first: preflight records it as a critical result and primary
preparation refuses on it at every entry, before any further change. It requires one
positively complete strict MultiClusterHub LIST with exactly one item, like activation.

The accepted set is ACM_MINOR_CONTRACTS itself. The collection mirror is
plugins/module_utils/migration_activation.acm_minor_contract;
tests/test_preflight_acm_minor_parity.py holds the two equal.
"""

from typing import Any, Dict, Optional

from lib.constants import ACM_NAMESPACE
from lib.migration_evidence import ACM_MINOR_CONTRACTS, MigrationEvidenceError, controller_contract_for_acm_minor
from lib.strict_read import StrictReadOutcome
from lib.utils import parse_acm_version

MCH_GROUP = "operator.open-cluster-management.io"
MCH_VERSION = "v1"
MCH_PLURAL = "multiclusterhubs"

MULTICLUSTERHUB_UNREADABLE = "multiclusterhub_unreadable"
MULTICLUSTERHUB_NOT_UNIQUE = "multiclusterhub_not_unique"


def read_multiclusterhubs(client: Any) -> StrictReadOutcome:
    """One strict LIST of a hub's MultiClusterHubs. A raised error is an unreadable outcome, never an answer."""
    try:
        outcome = client.list_custom_resources_strict(
            group=MCH_GROUP, version=MCH_VERSION, plural=MCH_PLURAL, namespace=ACM_NAMESPACE
        )
    except Exception as exc:  # any failure of the read is unreadable, never an inventory
        return StrictReadOutcome.error(f"read raised {type(exc).__name__}")
    if not isinstance(outcome, StrictReadOutcome):
        return StrictReadOutcome.error("the read returned no strict outcome")
    return outcome


def acm_minor_contract(outcome: Any) -> Dict[str, Any]:
    """The controller-contract decision for one hub's strict MultiClusterHub LIST.

    Returns ``supported``, the refusal ``code`` (``multiclusterhub_unreadable``,
    ``multiclusterhub_not_unique`` or ``unknown_acm_minor``; None when supported), the
    ``version``, ``acm_minor`` and ``controller_contract`` it established (None where it
    could not), and the operator ``message``.
    """
    version: Any = None
    minor: Optional[str] = None
    try:
        if not isinstance(outcome, StrictReadOutcome) or not outcome.is_success:
            detail = _detail(outcome)
            raise MigrationEvidenceError(
                MULTICLUSTERHUB_UNREADABLE,
                f"the MultiClusterHub inventory in {ACM_NAMESPACE} is not positively complete ({detail})",
            )
        if len(outcome.items) != 1:
            raise MigrationEvidenceError(
                MULTICLUSTERHUB_NOT_UNIQUE,
                f"expected exactly one MultiClusterHub in {ACM_NAMESPACE}, found {len(outcome.items)}",
            )
        item = outcome.items[0]
        status = item.get("status") if isinstance(item, dict) else None
        version = status.get("currentVersion") if isinstance(status, dict) else None
        parsed = parse_acm_version(version)
        minor = f"{parsed[0]}.{parsed[1]}" if parsed else None
        contract = controller_contract_for_acm_minor(minor)
    except MigrationEvidenceError as exc:
        return {
            "supported": False,
            "code": exc.code,
            "version": version,
            "acm_minor": minor,
            "controller_contract": None,
            "message": _refusal_message(exc, version, minor),
        }
    return {
        "supported": True,
        "code": None,
        "version": version,
        "acm_minor": minor,
        "controller_contract": contract,
        "message": f"ACM {version} (minor {minor}) maps to the pinned controller contract {contract}",
    }


def _detail(outcome: Any) -> str:
    if not isinstance(outcome, StrictReadOutcome):
        return "no strict read"
    return f"{outcome.status.value}: {outcome.reason}" if outcome.reason else outcome.status.value


def _refusal_message(exc: MigrationEvidenceError, version: Any, minor: Optional[str]) -> str:
    if exc.code != "unknown_acm_minor":
        return str(exc)
    detail = (
        f"ACM version {version!r} is not parseable"
        if minor is None
        else f"ACM {version} (minor {minor}) has no pinned controller contract"
    )
    return f"{exc.code}: {detail}; accepted minors: {', '.join(ACM_MINOR_CONTRACTS)}"
