"""Live RBAC bootstrap certification for release validation.

This module validates applied RBAC permissions end-to-end using SubjectAccessReview
against a live or disposable cluster. It confirms that bootstrapped service accounts
have the required permissions for switchover, restore-only, decommission, and
old-hub finalization flows.

The certification scenario is opt-in via ACM_ENABLE_LIVE_RBAC_CERTIFICATION=1 and
requires explicit cluster context configuration in the release profile.
"""

from __future__ import annotations

import json
import re
import subprocess
from dataclasses import dataclass
from hashlib import sha256
from pathlib import Path
from typing import Iterable, Literal

from lib.rbac_validator import RBACValidator
from tests.release.contracts.models import HubProfile
from tests.release.reporting.redaction import RedactionError, sanitize_text

VALID_ROLES = ("operator", "validator")
RBAC_CERTIFICATION_CAPABILITY = "rbac-certification"
RBAC_SERVICE_ACCOUNT_FORMAT = "system:serviceaccount:{namespace}:{name}"
RBAC_DEFAULT_NAMESPACE = "acm-switchover"
RBAC_DEFAULT_SERVICE_ACCOUNT = "acm-switchover-operator"

FORBIDDEN_PERMISSIONS = (
    ("rbac.authorization.k8s.io", "clusterrolebindings", "create", None),
    ("rbac.authorization.k8s.io", "clusterrolebindings", "update", None),
    ("rbac.authorization.k8s.io", "clusterroles", "update", None),
    ("", "secrets", "list", "kube-system"),
    ("", "pods/exec", "create", "open-cluster-management"),
)


@dataclass(frozen=True)
class PermissionCheck:
    """A single RBAC permission to verify via SubjectAccessReview."""

    api_group: str
    resource: str
    verb: str
    namespace: str | None = None
    # Object name, for a permission the shipped rule grants on one named object (#694).
    name: str | None = None

    def as_sar_spec(self) -> dict:
        """Build SubjectAccessReview spec for this permission."""
        spec = {
            "resourceAttributes": {
                "verb": self.verb,
                "resource": self.resource,
            }
        }
        if self.api_group:
            spec["resourceAttributes"]["group"] = self.api_group
        if self.namespace:
            spec["resourceAttributes"]["namespace"] = self.namespace
        if self.name:
            spec["resourceAttributes"]["name"] = self.name
        return spec


@dataclass(frozen=True)
class CertificationAssertion:
    """A single certification assertion result."""

    capability: str
    name: str
    status: Literal["passed", "failed"]
    expected: str
    actual: str
    evidence_path: str
    message: str


@dataclass(frozen=True)
class CertificationResult:
    """Result of RBAC live certification."""

    status: Literal["passed", "failed", "skipped"]
    assertions: list[CertificationAssertion]
    reason: str | None = None


@dataclass(frozen=True)
class SARCheckResult:
    """Result of a single SubjectAccessReview API call."""

    allowed: bool
    evidence_path: str
    error: str | None = None


def _get_required_permissions(
    *,
    role: str,
    include_decommission: bool,
    include_old_hub_finalization: bool,
) -> list[PermissionCheck]:
    """Build the permission matrix for certification based on role and flags.

    The Python RBAC validator is the source of truth; collection parity tests keep
    the Ansible expansion aligned with the same matrix.
    """
    if role not in VALID_ROLES:
        raise ValueError(f"Invalid role: {role}")
    if role != "operator" and include_decommission:
        raise ValueError("include_decommission is only valid for the operator role")
    if role != "operator" and include_old_hub_finalization:
        raise ValueError("include_old_hub_finalization is only valid for the operator role")

    cluster_perms = (
        RBACValidator.OPERATOR_CLUSTER_PERMISSIONS
        if role == "operator"
        else RBACValidator.VALIDATOR_CLUSTER_PERMISSIONS
    )
    namespace_perms = (
        RBACValidator.OPERATOR_HUB_NAMESPACE_PERMISSIONS
        if role == "operator"
        else RBACValidator.VALIDATOR_HUB_NAMESPACE_PERMISSIONS
    )

    permissions: list[PermissionCheck] = []
    permissions.extend(_expand_permission_entries(cluster_perms))
    for namespace, entries in namespace_perms.items():
        permissions.extend(_expand_permission_entries(entries, namespace=namespace))
    if include_decommission:
        permissions.extend(_expand_permission_entries(RBACValidator.DECOMMISSION_PERMISSIONS))
        for namespace, entries in RBACValidator.DECOMMISSION_NAMESPACE_PERMISSIONS.items():
            permissions.extend(_expand_permission_entries(entries, namespace=namespace))
    if include_old_hub_finalization:
        permissions.extend(_expand_permission_entries(RBACValidator.OLD_HUB_FINALIZATION_PERMISSIONS))
    return list(dict.fromkeys(permissions))


def _expand_permission_entries(
    entries: list[tuple[str, str, list[str]]],
    namespace: str | None = None,
) -> list[PermissionCheck]:
    return [
        PermissionCheck(
            api_group=api_group,
            resource=resource,
            verb=verb,
            namespace=namespace,
            name=RBACValidator.NAMED_OBJECT_PERMISSIONS.get((namespace, api_group, resource)),
        )
        for api_group, resource, verbs in entries
        for verb in verbs
    ]


def _get_forbidden_permissions() -> list[PermissionCheck]:
    """Return dangerous permissions that release service accounts must not hold."""
    return [
        PermissionCheck(
            api_group=api_group,
            resource=resource,
            verb=verb,
            namespace=namespace,
        )
        for api_group, resource, verb, namespace in FORBIDDEN_PERMISSIONS
    ]


def _permission_name(permission: PermissionCheck) -> str:
    scope = f"namespace={permission.namespace}" if permission.namespace else "cluster"
    target = f"{permission.resource}/{permission.name}" if permission.name else permission.resource
    return f"{permission.api_group or 'core'}/{target}:{permission.verb}@{scope}"


def _safe_filename_component(value: str | None) -> str:
    normalized = value or "cluster"
    return re.sub(r"[^A-Za-z0-9_.-]+", "-", normalized).strip("-") or "core"


def _evidence_stem(permission: PermissionCheck) -> str:
    digest = sha256(
        json.dumps(
            {
                "api_group": permission.api_group,
                "resource": permission.resource,
                "verb": permission.verb,
                "namespace": permission.namespace,
                # Only a named permission carries the key, so every other digest is unchanged.
                **({"name": permission.name} if permission.name else {}),
            },
            sort_keys=True,
        ).encode("utf-8")
    ).hexdigest()[:12]
    parts = [
        "sar",
        _safe_filename_component(permission.namespace),
        _safe_filename_component(permission.api_group or "core"),
        _safe_filename_component(permission.resource),
        _safe_filename_component(permission.verb),
        digest,
    ]
    return "-".join(parts)


def _sanitize_artifact_text(text: str) -> str:
    try:
        return sanitize_text(text).text
    except RedactionError as exc:
        return f"[REDACTED: {exc.rejected_class}]"


def _write_sar_evidence(
    *,
    evidence_file: Path,
    request: dict,
    returncode: int | None,
    stdout: str,
    stderr: str,
    exception: str | None = None,
) -> None:
    response = None
    if stdout:
        try:
            response = json.loads(stdout)
        except json.JSONDecodeError:
            response = None
    payload = {
        "schema_version": 1,
        "request": request,
        "result": {
            "returncode": returncode,
            "response": response,
            "stdout": _sanitize_artifact_text(stdout),
            "stderr": _sanitize_artifact_text(stderr),
            "exception": exception,
        },
    }
    evidence_file.write_text(json.dumps(payload, indent=2), encoding="utf-8")


def _check_permission_via_sar(
    *,
    kubeconfig: str,
    context: str,
    permission: PermissionCheck,
    service_account: str,
    artifact_dir: Path,
) -> SARCheckResult:
    """Check a single permission via SubjectAccessReview with impersonation.

    Returns a structured result with allow/deny state, evidence path, and any
    operational error encountered before SAR authorization could be evaluated.
    """
    sar_manifest = {
        "apiVersion": "authorization.k8s.io/v1",
        "kind": "SubjectAccessReview",
        "spec": {
            **permission.as_sar_spec(),
            "user": service_account,
        },
    }

    artifact_dir.mkdir(parents=True, exist_ok=True)
    stem = _evidence_stem(permission)
    sar_file = artifact_dir / f"{stem}-request.json"
    evidence_file = artifact_dir / f"{stem}-evidence.json"
    sar_file.write_text(json.dumps(sar_manifest, indent=2), encoding="utf-8")

    command = [
        "oc",
        "--kubeconfig",
        kubeconfig,
        "--context",
        context,
        "create",
        "-f",
        str(sar_file),
        "-o",
        "json",
    ]

    try:
        completed = subprocess.run(
            command,
            text=True,
            capture_output=True,
            check=False,
            timeout=30,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        error = f"{type(exc).__name__}: {exc}"
        _write_sar_evidence(
            evidence_file=evidence_file,
            request=sar_manifest,
            returncode=None,
            stdout="",
            stderr="",
            exception=error,
        )
        return SARCheckResult(False, str(evidence_file), error)

    if completed.returncode != 0:
        error = f"oc create SubjectAccessReview failed with return code {completed.returncode}"
        _write_sar_evidence(
            evidence_file=evidence_file,
            request=sar_manifest,
            returncode=completed.returncode,
            stdout=completed.stdout or "",
            stderr=completed.stderr or "",
        )
        return SARCheckResult(False, str(evidence_file), error)

    try:
        result = json.loads(completed.stdout or "{}")
        allowed = result.get("status", {}).get("allowed", False)
        _write_sar_evidence(
            evidence_file=evidence_file,
            request=sar_manifest,
            returncode=completed.returncode,
            stdout=completed.stdout or "",
            stderr=completed.stderr or "",
        )
        return SARCheckResult(bool(allowed), str(evidence_file))
    except json.JSONDecodeError:
        error = "SubjectAccessReview response was not valid JSON"
        _write_sar_evidence(
            evidence_file=evidence_file,
            request=sar_manifest,
            returncode=completed.returncode,
            stdout=completed.stdout or "",
            stderr=completed.stderr or "",
        )
        return SARCheckResult(False, str(evidence_file), error)


def _certification_enabled() -> bool:
    """Check if live RBAC certification is enabled via environment variable."""
    import os

    return os.environ.get("ACM_ENABLE_LIVE_RBAC_CERTIFICATION", "").lower() in {
        "1",
        "true",
        "yes",
    }


def _evaluate_permissions(
    *,
    permissions: Iterable[PermissionCheck],
    expect_allowed: bool,
    hub: HubProfile,
    service_account: str,
    artifact_dir: Path,
) -> tuple[list[CertificationAssertion], int, int]:
    """Run SAR checks for permissions; return (assertions, unexpected_count, error_count).

    expect_allowed=True evaluates required permissions (denied = failure);
    expect_allowed=False evaluates forbidden permissions (allowed = failure).
    """
    expected = "allowed" if expect_allowed else "denied"
    assertions: list[CertificationAssertion] = []
    unexpected_count = 0
    error_count = 0
    for permission in permissions:
        sar_result = _check_permission_via_sar(
            kubeconfig=hub.kubeconfig,
            context=hub.context,
            permission=permission,
            service_account=service_account,
            artifact_dir=artifact_dir,
        )
        perm_name = _permission_name(permission)
        if sar_result.error:
            error_count += 1
            assertions.append(
                CertificationAssertion(
                    capability=RBAC_CERTIFICATION_CAPABILITY,
                    name=perm_name,
                    status="failed",
                    expected=expected,
                    actual="error",
                    evidence_path=sar_result.evidence_path,
                    message=f"SAR check failed for {service_account}: {sar_result.error}",
                )
            )
        elif sar_result.allowed != expect_allowed:
            unexpected_count += 1
            assertions.append(
                CertificationAssertion(
                    capability=RBAC_CERTIFICATION_CAPABILITY,
                    name=perm_name,
                    status="failed",
                    expected=expected,
                    actual="allowed" if sar_result.allowed else "denied",
                    evidence_path=sar_result.evidence_path,
                    message=(
                        f"Permission denied for {service_account}"
                        if expect_allowed
                        else f"Forbidden permission allowed for {service_account}"
                    ),
                )
            )
        else:
            assertions.append(
                CertificationAssertion(
                    capability=RBAC_CERTIFICATION_CAPABILITY,
                    name=perm_name,
                    status="passed",
                    expected=expected,
                    actual=expected,
                    evidence_path=sar_result.evidence_path,
                    message=(
                        f"Permission allowed for {service_account}"
                        if expect_allowed
                        else f"Forbidden permission denied for {service_account}"
                    ),
                )
            )
    return assertions, unexpected_count, error_count


def certify_rbac_permissions(
    *,
    hub: HubProfile,
    hub_name: str,
    artifact_dir: Path,
    role: str = "operator",
    namespace: str = RBAC_DEFAULT_NAMESPACE,
    service_account: str = RBAC_DEFAULT_SERVICE_ACCOUNT,
    include_decommission: bool = False,
    include_old_hub_finalization: bool = False,
    include_forbidden_permissions: bool = True,
) -> CertificationResult:
    """Certify RBAC permissions on a live cluster using SubjectAccessReview.

    Args:
        hub: Hub profile with kubeconfig and context
        hub_name: Human-readable hub identifier (e.g., "primary")
        artifact_dir: Directory to write certification artifacts
        role: Role to certify (operator or validator)
        namespace: Namespace where service account exists
        service_account: Service account name to impersonate
        include_decommission: Include the decommission permission surface (required
            namespaced reads in open-cluster-management and the delete extras)
        include_old_hub_finalization: Include old-hub MCO delete permission

    Returns:
        CertificationResult with status and detailed assertions
    """
    if not _certification_enabled():
        return CertificationResult(
            status="skipped",
            assertions=[],
            reason="ACM_ENABLE_LIVE_RBAC_CERTIFICATION is not set",
        )

    if role not in VALID_ROLES:
        return CertificationResult(
            status="failed",
            assertions=[
                CertificationAssertion(
                    capability=RBAC_CERTIFICATION_CAPABILITY,
                    name="role-validation",
                    status="failed",
                    expected=f"one of {VALID_ROLES}",
                    actual=role,
                    evidence_path="",
                    message=f"Invalid role: {role}",
                )
            ],
            reason=f"Invalid role: {role}",
        )

    artifact_dir.mkdir(parents=True, exist_ok=True)

    try:
        permissions = _get_required_permissions(
            role=role,
            include_decommission=include_decommission,
            include_old_hub_finalization=include_old_hub_finalization,
        )
    except ValueError as exc:
        return CertificationResult(
            status="failed",
            assertions=[
                CertificationAssertion(
                    capability=RBAC_CERTIFICATION_CAPABILITY,
                    name="scope-validation",
                    status="failed",
                    expected="valid RBAC certification scope",
                    actual=str(exc),
                    evidence_path="",
                    message=str(exc),
                )
            ],
            reason=str(exc),
        )

    sa_full_name = RBAC_SERVICE_ACCOUNT_FORMAT.format(namespace=namespace, name=service_account)

    assertions, denied_count, error_count = _evaluate_permissions(
        permissions=permissions,
        expect_allowed=True,
        hub=hub,
        service_account=sa_full_name,
        artifact_dir=artifact_dir,
    )
    forbidden_allowed_count = 0
    if include_forbidden_permissions:
        forbidden_assertions, forbidden_allowed_count, forbidden_errors = _evaluate_permissions(
            permissions=_get_forbidden_permissions(),
            expect_allowed=False,
            hub=hub,
            service_account=sa_full_name,
            artifact_dir=artifact_dir,
        )
        assertions.extend(forbidden_assertions)
        error_count += forbidden_errors

    failed_count = denied_count + forbidden_allowed_count + error_count
    status = "passed" if failed_count == 0 else "failed"
    reason = None if failed_count == 0 else f"{failed_count} RBAC assertions failed"

    # Write summary artifact
    summary = {
        "schema_version": 1,
        "status": status,
        "hub": hub_name,
        "role": role,
        "service_account": sa_full_name,
        "include_decommission": include_decommission,
        "include_old_hub_finalization": include_old_hub_finalization,
        "include_forbidden_permissions": include_forbidden_permissions,
        "total_permissions": len(permissions),
        "denied_count": denied_count,
        "forbidden_allowed_count": forbidden_allowed_count,
        "error_count": error_count,
        "failed_count": failed_count,
        "assertions": [
            {
                "capability": a.capability,
                "name": a.name,
                "status": a.status,
                "expected": a.expected,
                "actual": a.actual,
                "evidence_path": a.evidence_path,
                "message": a.message,
            }
            for a in assertions
        ],
    }
    (artifact_dir / f"rbac-certification-{hub_name}.json").write_text(json.dumps(summary, indent=2), encoding="utf-8")

    return CertificationResult(status=status, assertions=assertions, reason=reason)
