"""Centralized constants for ACM switchover."""

import logging
import math
import os
import re
from typing import Optional

# Exit codes
EXIT_SUCCESS = 0
EXIT_FAILURE = 1
EXIT_INTERRUPT = 130
STATUS_UNKNOWN = "unknown"

# CLI completion messages
DRY_RUN_SWITCHOVER_COMPLETION_MESSAGE = "[DRY-RUN] Would mark switchover completed"
DRY_RUN_SWITCHOVER_NEXT_STEPS_MESSAGE = "[DRY-RUN] Would show switchover completion next steps"
DRY_RUN_RESTORE_ONLY_COMPLETION_MESSAGE = "[DRY-RUN] Would mark restore-only completed"
DRY_RUN_RESTORE_ONLY_NEXT_STEPS_MESSAGE = "[DRY-RUN] Would show restore-only completion next steps"
SWITCHOVER_COMPLETED_SUCCESS_MESSAGE = "SWITCHOVER COMPLETED SUCCESSFULLY!"
RESTORE_ONLY_COMPLETED_SUCCESS_MESSAGE = "RESTORE-ONLY COMPLETED SUCCESSFULLY!"
OPERATION_LABEL_SWITCHOVER = "SWITCHOVER"
OPERATION_NOUN_SWITCHOVER = "switchover"
OPERATION_LABEL_RESTORE = "RESTORE"
OPERATION_NOUN_RESTORE = "restore"
PHASE_FLOW_NAME_SWITCHOVER = "switchover"
PHASE_FLOW_NAME_RESTORE_ONLY = "restore-only"
DEFAULT_RESTORE_METHOD = "full"
DEFAULT_OLD_HUB_ACTION = "none"
SWITCHOVER_COMPLETED_AT_MESSAGE = "\nSwitchover completed at: %s"
RESTORE_ONLY_COMPLETED_AT_MESSAGE = "\nRestore completed at: %s"
WORKFLOW_NEXT_STEPS_HEADER = "\nNext steps:"
SWITCHOVER_NEXT_STEP_MESSAGES = (
    "  1. Inform stakeholders that switchover is complete",
    "  2. Provide new hub connection details",
    "  3. Verify applications are functioning correctly",
    "  4. Optionally decommission old hub with: --decommission",
)
RESTORE_ONLY_NEXT_STEP_MESSAGES = (
    "  1. Verify managed clusters are connected and healthy",
    "  2. Inform stakeholders that restore is complete",
    "  3. Provide new hub connection details",
)
WORKFLOW_BLANK_LINE = ""
# Step names of the klusterlet wrong-hub gate (#352): an unversioned marker predates the fix.
LEGACY_KLUSTERLET_STEP = "verify_klusterlet_connections"
CURRENT_KLUSTERLET_STEP = "verify_klusterlet_connections_v2"
LEGACY_KLUSTERLET_PROVENANCE_WARNING = (
    "The klusterlet verification marker %s in this state file is of unknown provenance: it may predate the "
    "wrong-hub verification fix and may not reflect a real verification. This tool is not re-verifying it on this "
    "resume. See the operator hold in docs/operations/usage.md, section 'Legacy Python klusterlet checkpoint hold'."
)
WORKFLOW_BANNER = "=" * 60
WORKFLOW_LEADING_BANNER = "\n" + WORKFLOW_BANNER
WORKFLOW_ALREADY_COMPLETED_MESSAGE = "%s ALREADY COMPLETED"
WORKFLOW_STATE_AGE_MESSAGE = "Existing state file age: %s minutes"
WORKFLOW_NO_PHASES_EXECUTED_MESSAGE = "No phases were executed on this run."
WORKFLOW_STATE_FILE_MESSAGE = "State file: %s"
WORKFLOW_STALE_COMPLETED_STATE_MESSAGE = "⚠️  DETECTED STALE COMPLETED STATE"
WORKFLOW_STALE_COMPLETED_DETAIL_MESSAGE = "%s appears already completed, but state file is %s old."
WORKFLOW_START_FRESH_MESSAGE = "To start a fresh %s:"
WORKFLOW_REMOVE_STATE_FILE_OPTION = "  1. Remove state file: rm %s"
WORKFLOW_RESET_STATE_OPTION = "  2. Or use: --reset-state"
WORKFLOW_FORCE_STALE_STATE_OPTION = "  3. Or use: --force to override (use with caution)"
WORKFLOW_STALE_STATE_FORCE_REQUIRED_MESSAGE = (
    "Use --force to proceed with stale state, or remove/reset state file to start fresh."
)
WORKFLOW_FORCE_RESET_FRESH_MESSAGE = "--force used: Resetting state to start fresh %s"
WORKFLOW_RESUMING_FAILED_STATE_MESSAGE = "⚠️  RESUMING FROM FAILED STATE"
WORKFLOW_LAST_ERROR_MESSAGE = "Last error: %s"
WORKFLOW_FAILED_AT_PHASE_MESSAGE = "Failed at phase: %s"
WORKFLOW_RETRY_FROM_PHASE_MESSAGE = "Will retry from this phase"
WORKFLOW_CANNOT_DETERMINE_FAILED_PHASE_MESSAGE = "Cannot determine which phase failed from error history"
WORKFLOW_OPTIONS_MESSAGE = "Options:"
WORKFLOW_RESET_STATE_FRESH_OPTION = "  2. Or use: --reset-state to start fresh"
WORKFLOW_FORCE_RESET_RETRY_OPTION = "  3. Or use: --force to reset and retry from beginning"
WORKFLOW_FAILED_STATE_FORCE_REQUIRED_MESSAGE = (
    "Use --force to reset state and retry, or remove state file to start fresh."
)
WORKFLOW_NON_RUNNABLE_PHASE_MESSAGE = "State phase '%s' is not runnable in %s flow."
WORKFLOW_NO_RUNNABLE_PHASE_MATCHED_MESSAGE = "No runnable phase matched current state."

# Timeouts (in seconds)
RESTORE_WAIT_TIMEOUT = 1800
RESTORE_POLL_INTERVAL = 30
RESTORE_FAST_POLL_INTERVAL = 10
RESTORE_FAST_POLL_TIMEOUT = 120

CLUSTER_VERIFY_TIMEOUT = 600
CLUSTER_VERIFY_INTERVAL = 30

OBSERVABILITY_TERMINATE_TIMEOUT = 300
OBSERVABILITY_TERMINATE_INTERVAL = 10

DECOMMISSION_POD_TIMEOUT = 1200
DECOMMISSION_POD_INTERVAL = 30

# API request timeout for delete operations (prevents hanging API calls)
DELETE_REQUEST_TIMEOUT = 30

# R4-04 Restore-cleanup transaction (July design section 4a), parity-shared with the
# collection: guarded DELETE attempts after the first (each repeats the full final-GET
# validation), the bounded absence poll after an accepted DELETE, and each DELETE's own
# request timeout. The design fixes none of the values.
RESTORE_CLEANUP_CONFLICT_RETRY_LIMIT = 3
RESTORE_CLEANUP_POLL_TIMEOUT = 300
RESTORE_CLEANUP_POLL_INTERVAL = 5
RESTORE_CLEANUP_REQUEST_TIMEOUT = 30

# ManagedCluster deletion wait (for finalizers to complete before MCH deletion)
MANAGED_CLUSTER_DELETE_TIMEOUT = 300
MANAGED_CLUSTER_DELETE_INTERVAL = 10

# ACM operator pod prefix (these pods remain after MCH deletion)
ACM_OPERATOR_POD_PREFIX = "multiclusterhub-operator"

# Observability pod readiness timeout
OBSERVABILITY_POD_TIMEOUT = 300

# #599: wait for the Observability operator to create observatorium-api and thanos-compact after
# activation restores MultiClusterObservability; one limit, in elapsed time, for both together. The
# collection's retries and delay in roles/post_activation/tasks/verify_observability.yml match.
OBSERVABILITY_WORKLOAD_WAIT_TIMEOUT = 600
OBSERVABILITY_WORKLOAD_WAIT_INTERVAL = 10
OBSERVABILITY_WORKLOAD_WAIT_LOG_INTERVAL = 60

# Velero restore wait timeout
VELERO_RESTORE_TIMEOUT = 300

# Secret visibility wait (for klusterlet bootstrap secret)
SECRET_VISIBILITY_TIMEOUT = 10
SECRET_VISIBILITY_INTERVAL = 1

# Klusterlet post-remediation recheck wait (hub-kubeconfig-secret convergence)
KLUSTERLET_RECHECK_TIMEOUT = 300
KLUSTERLET_RECHECK_INTERVAL = 10
KLUSTERLET_WORKER_TIMEOUT = 180
KLUSTERLET_API_READ_TIMEOUT = 30
KLUSTERLET_WORKER_TIMEOUT_MESSAGE = "Timed out %s klusterlet for %s after %s seconds"
KLUSTERLET_RESULT_VERIFIED = "verified"
KLUSTERLET_RESULT_WRONG_HUB = "wrong_hub"
KLUSTERLET_RESULT_UNREACHABLE = "unreachable"
KLUSTERLET_RESULT_UNVERIFIED = "unverified"
# R4-06 endpoint identity reason codes (amendment 2026-10-15 §2.8)
KLUSTERLET_REASON_ENDPOINT_UNAVAILABLE = "endpoint_unavailable"
KLUSTERLET_REASON_ENDPOINT_MALFORMED = "endpoint_malformed"
KLUSTERLET_REASON_ENDPOINT_MISMATCH_UNVERIFIED = "endpoint_mismatch_unverified"
KLUSTERLET_REASON_EXPECTED_ENDPOINT_UNAVAILABLE = "expected_endpoint_unavailable"
KLUSTERLET_REASON_EXPECTED_ENDPOINT_MALFORMED = "expected_endpoint_malformed"
KLUSTERLET_REASON_EXPECTED_ENDPOINT_CHANGED = "expected_endpoint_changed"
KLUSTERLET_REASON_CONTEXT_AMBIGUOUS = "context_ambiguous"
KLUSTERLET_REASON_CLIENT_ENDPOINT_MISMATCH = "client_endpoint_mismatch"
# #628: the new hub refused the <cluster>-import Secret read (HTTP 403)
KLUSTERLET_REASON_IMPORT_SECRET_FORBIDDEN = "import_secret_forbidden"  # nosec B105
KLUSTERLET_RESULT_FAILED = "failed"
KLUSTERLET_RESULT_WORKER_TIMEOUT = "worker_timeout"
KLUSTERLET_RESULT_NO_CONTEXT = "no_context"

# Parallel cluster verification settings
CLUSTER_VERIFY_MAX_WORKERS = 10

# Maximum kubeconfig file size (10MB default, inclusive) to prevent memory exhaustion.
# ACM_KUBECONFIG_MAX_SIZE (bytes) may raise or lower it but never disable it: an absent,
# non-numeric, zero, or negative value resolves to the default (design 2026-07-29 §1).
DEFAULT_KUBECONFIG_SIZE = 10 * 1024 * 1024  # 10MB


def kubeconfig_size_limit(raw: Optional[str]) -> int:
    """Resolve the kubeconfig size limit from an ACM_KUBECONFIG_MAX_SIZE value."""
    if raw is None:
        return DEFAULT_KUBECONFIG_SIZE
    try:
        value = int(raw)
    except ValueError:
        value = 0
    return value if value > 0 else DEFAULT_KUBECONFIG_SIZE


def kubeconfig_size_override_ignored(raw: Optional[str]) -> bool:
    """True when ACM_KUBECONFIG_MAX_SIZE is set but cannot be honoured (it never disables the limit).

    Reported by the caller at load time, through the run's configured logging.
    """
    if raw is None:
        return False
    try:
        return int(raw) <= 0
    except ValueError:
        return True


MAX_KUBECONFIG_SIZE = kubeconfig_size_limit(os.environ.get("ACM_KUBECONFIG_MAX_SIZE"))

# Namespaces
BACKUP_NAMESPACE = "open-cluster-management-backup"
OADP_NAMESPACE = "openshift-adp"
OBSERVABILITY_NAMESPACE = "open-cluster-management-observability"
ACM_NAMESPACE = "open-cluster-management"
# MCE (used for auto-import strategy ConfigMap)
MCE_NAMESPACE = "multicluster-engine"
GLOBAL_SET_NAMESPACE = "open-cluster-management-global-set"
# Managed cluster agent namespace (on spoke clusters)
MANAGED_CLUSTER_AGENT_NAMESPACE = "open-cluster-management-agent"
# Fixed spoke RBAC preflight outcomes (#433)
AGENT_NAMESPACE_FORBIDDEN = "agent_namespace_forbidden"
AGENT_NAMESPACE_MISSING = "agent_namespace_missing"
MANAGED_CLUSTER_RBAC_VALIDATED = "validated"
MANAGED_CLUSTER_RBAC_PERMISSION_DENIED = "permission_denied"
MANAGED_CLUSTER_RBAC_REVIEW_FAILED = "review_failed"
MANAGED_CLUSTER_RBAC_UNREACHABLE = "unreachable"

# Secrets (these are Kubernetes secret names, not passwords)
# The RBAC review messages name the Thanos object-storage Secret (#694). They read it under
# THANOS_OBJECT_STORAGE_OBJECT_NAME: CodeQL's clear-text-logging query treats data read through
# a name containing "secret" as sensitive.
THANOS_OBJECT_STORAGE_OBJECT_NAME = "thanos-object-storage"
THANOS_OBJECT_STORAGE_SECRET = THANOS_OBJECT_STORAGE_OBJECT_NAME  # nosec B105
HUB_KUBECONFIG_SECRET_NAME = "hub-kubeconfig-secret"  # nosec B105
BOOTSTRAP_HUB_KUBECONFIG_SECRET_NAME = "bootstrap-hub-kubeconfig"  # nosec B105

# ACM Resource Names
RESTORE_PASSIVE_SYNC_NAME = "restore-acm-passive-sync"
RESTORE_FULL_NAME = "restore-acm-full"
MANAGED_CLUSTER_RESTORE_NAME = "restore-acm-activate"
BACKUP_SCHEDULE_DEFAULT_NAME = "acm-hub-backup"
BACKUP_STORAGE_LOCATION_RESOURCE = "backupstoragelocations"

# ManagedCluster API identifiers
MANAGED_CLUSTER_API_GROUP = "cluster.open-cluster-management.io"
MANAGED_CLUSTER_API_VERSION = "v1"
MANAGED_CLUSTER_PLURAL = "managedclusters"

# ACM cluster-backup-operator CRDs (BackupSchedule, Restore) share the
# ManagedCluster API group but use v1beta1.
CLUSTER_BACKUP_API_GROUP = MANAGED_CLUSTER_API_GROUP
CLUSTER_BACKUP_API_VERSION = "v1beta1"
CLUSTER_BACKUP_API_VERSION_FULL = f"{CLUSTER_BACKUP_API_GROUP}/{CLUSTER_BACKUP_API_VERSION}"
BACKUP_SCHEDULE_PLURAL = "backupschedules"
RESTORE_PLURAL = "restores"

# MultiClusterObservability API identifiers
OBSERVABILITY_API_GROUP = "observability.open-cluster-management.io"
# Promoted from the literal at modules/post_activation.py:569 so the drain scope has
# one owner. Mirrored in the collection; a parity test holds the two equal.
OBSERVABILITY_POD_LABEL_SELECTOR = "observability.open-cluster-management.io/name=observability"
MULTICLUSTEROBSERVABILITIES_PLURAL = "multiclusterobservabilities"

# Hive ClusterDeployment API identifiers
HIVE_CLUSTERDEPLOYMENT_API_GROUP = "hive.openshift.io"
HIVE_CLUSTERDEPLOYMENT_API_VERSION = "v1"
HIVE_CLUSTERDEPLOYMENT_PLURAL = "clusterdeployments"

# ManagedCluster expectation state keys and modes
EXPECTED_MANAGED_CLUSTER_NAMES_KEY = "expected_managed_cluster_names"
EXPECTED_MANAGED_CLUSTER_COUNT_KEY = "expected_managed_cluster_count"
MANAGED_CLUSTER_EXPECTATION_KEY = "managed_cluster_expectation_mode"
MANAGED_CLUSTER_EXPECTATION_RESTORE_ONLY = "restore_only"
MANAGED_CLUSTER_EXPECTATION_DERIVED_FROM_PREFLIGHT = "derived_from_preflight"
MANAGED_CLUSTER_EXPECTATION_EXPLICIT_EMPTY_ALLOWED = "explicit_empty_allowed"
MANAGED_CLUSTER_EXPECTATION_EXPLICIT_MINIMUM = "explicit_minimum"
# The CLI flag a journaled expected-name waiver records as its `flag` (R4-04 July section 2).
MANAGED_CLUSTER_EXPECTATION_WAIVER_FLAG = "--skip-managed-cluster-expectations"

# State file naming and location
STATE_DIR_ENV_VAR = "ACM_SWITCHOVER_STATE_DIR"
STATE_DIR_DEFAULT = ".state"
STATE_FILE_NAME_PREFIX = "switchover-"
STATE_FILE_PRIMARY_RESTORE_ONLY_LABEL = "restore-only"
STATE_FILE_SECONDARY_NONE_LABEL = "none"

# Argo CD durable state keys
STATE_KEY_ARGOCD_PAUSED_APPS = "argocd_paused_apps"
STATE_KEY_ARGOCD_RUN_ID = "argocd_run_id"
STATE_KEY_ARGOCD_DISCOVERY_NAMESPACES = "argocd_discovery_namespaces"
STATE_KEY_ARGOCD_PAUSED_APP_HUB = "hub"
STATE_KEY_RESUME_SUMMARY = "resume_summary"
RESUME_START_PHASE_KEY = "resume_start_phase"

# Hub role identifiers
HUB_ROLE_PRIMARY = "primary"
HUB_ROLE_SECONDARY = "secondary"

# Durable workflow step identifiers
STEP_PAUSE_ARGOCD_APPS = "pause_argocd_apps"

# Argo CD resource identifiers
ARGOCD_APPLICATIONS_RESOURCE = "applications.argoproj.io"
ARGOCD_PAUSED_BY_ANNOTATION = "acm-switchover.argoproj.io/paused-by"

# RBAC validation cache keys
RBAC_CACHE_KEY_ALL_PERMISSIONS = "all_permissions"
RBAC_CACHE_KEY_DECOMMISSION_PERMISSIONS = "decommission_permissions"

# Observability Components
THANOS_COMPACTOR_STATEFULSET = "observability-thanos-compact"
THANOS_COMPACTOR_LABEL_SELECTOR = "app.kubernetes.io/name=thanos-compact"
OBSERVATORIUM_API_DEPLOYMENT = "observability-observatorium-api"

# ACM Spec Field Names
SPEC_VELERO_MANAGED_CLUSTERS_BACKUP_NAME = "veleroManagedClustersBackupName"
SPEC_SYNC_RESTORE_WITH_NEW_BACKUPS = "syncRestoreWithNewBackups"
SPEC_USE_MANAGED_SERVICE_ACCOUNT = "useManagedServiceAccount"

# ACM Spec Field Values
VELERO_BACKUP_LATEST = "latest"
VELERO_BACKUP_SKIP = "skip"
CLEANUP_BEFORE_RESTORE_VALUE = "CleanupRestored"

# Restore status message pattern for clusters that are already available
# (expected when running consecutive switchovers)
BENIGN_ALREADY_AVAILABLE_MESSAGE_PATTERN = r"^ManagedCluster [^ ]+ already available$"

# Patch verification settings
PATCH_VERIFY_MAX_RETRIES = 5
PATCH_VERIFY_RETRY_DELAY = 1  # seconds between retries

# Auto-import strategy (ACM 2.14+)
IMPORT_CONTROLLER_CONFIG_CM = "import-controller-config"
# Backward-compatible alias (keep existing constant name)
IMPORT_CONTROLLER_CONFIGMAP = IMPORT_CONTROLLER_CONFIG_CM
AUTO_IMPORT_STRATEGY_KEY = "autoImportStrategy"
AUTO_IMPORT_STRATEGY_DEFAULT = "ImportOnly"
AUTO_IMPORT_STRATEGY_SYNC = "ImportAndSync"

# ManagedCluster annotations
DISABLE_AUTO_IMPORT_ANNOTATION = "import.open-cluster-management.io/disable-auto-import"
IMMEDIATE_IMPORT_ANNOTATION = "import.open-cluster-management.io/immediate-import"

# Local cluster name (hub's self-managed cluster, excluded from counts)
LOCAL_CLUSTER_NAME = "local-cluster"

# The opt-in import Secret read extension (#628): cluster-wide get on Secrets for the
# operator, so post-activation can read <cluster>-import on the new hub.
IMPORT_SECRET_READ_CLUSTER_ROLE = "acm-switchover-import-secret-read"  # nosec B105
IMPORT_SECRET_READ_HOW_TO_APPLY = (
    f"apply the opt-in import Secret read extension (ClusterRole {IMPORT_SECRET_READ_CLUSTER_ROLE}, "
    "deploy/rbac/extensions/import-secret-read/) on the new hub: setup-rbac.sh --include-import-secret-read, "
    "Helm --set rbac.includeImportSecretReadClusterRole=true, or the collection's rbac_bootstrap with "
    "include_import_secret_read: true"
)

# CLI validation choices
VALIDATION_METHOD_CHOICES = ("passive", "full")
VALIDATION_OLD_HUB_ACTION_CHOICES = ("secondary", "decommission", "none")
VALIDATION_ACTIVATION_METHOD_CHOICES = ("patch", "restore")
VALIDATION_LOG_FORMAT_CHOICES = ("text", "json")
VALIDATION_SETUP_ROLE_CHOICES = ("operator", "validator", "both")
# Token lifetime duration, not token material.
TOKEN_DURATION_DEFAULT = "24h"  # nosec B105

# Public preflight logging policy. Values not mapped to one of these bounded,
# code-owned categories must use the opaque fallback.
PREFLIGHT_PUBLIC_CHECK_FALLBACK = "Preflight validation"
PREFLIGHT_PUBLIC_CHECK_MAX_INPUT_LENGTH = 160
PREFLIGHT_PUBLIC_CHECK_CATEGORIES = (
    ("ACM controller contract", "ACM controller contract"),
    ("ACM version matching", "ACM version matching"),
    ("ACM version", "ACM version"),
    ("API Connectivity", "API connectivity"),
    ("Auto-Import Strategy", "Auto-import strategy"),
    ("Backup status", "Backup status"),
    ("Activation backup eligibility", "Activation backup eligibility"),
    ("BackupSchedule configuration", "Backup schedule"),
    ("BackupStorageLocation", "Backup storage location"),
    ("Cluster CLI", "Cluster CLI"),
    ("ClusterDeployment preserveOnDelete", "Cluster deployment safety"),
    ("Clusters imported after backup", "Backup cluster coverage"),
    ("DataProtectionApplication", "Data protection application"),
    ("Kubeconfig User Names", "Kubeconfig identity"),
    ("Kubeconfig load", "Kubeconfig load"),
    ("ManagedCluster inventory", "Managed cluster inventory"),
    ("ManagedClusters in backup", "Managed cluster backup"),
    ("Namespace", "Namespace availability"),
    ("OADP operator", "OADP operator"),
    ("Observability object storage secret", "Observability storage"),
    ("ACM Observability", "ACM observability"),
    ("Passive sync restore", "Passive sync restore"),
    ("RBAC Permissions", "RBAC permissions"),
    ("Token Expiration", "Credential expiration"),
    ("jq availability", "Optional tooling"),
)

# Preflight display name (``details.check`` in the report) -> result ID (#606). A check both
# form factors run has the collection's ID. The other IDs stay different on purpose:
# tests/fixtures/preflight_result_ids.json declares each one, and
# tests/test_preflight_result_id_parity.py fails for a check that has no row here.
# {hub} and {namespace} rows are expanded below, so the lookup is always an exact match.
_PREFLIGHT_RESULT_ID_ROWS = {
    "ACM controller contract ({hub})": "preflight-acm-controller-contract-{hub}",
    "ACM version matching": "preflight-version-compatibility",
    "API Connectivity ({hub})": "preflight-kubeconfig-{hub}-connectivity",
    "Activation backup eligibility": "preflight-activation-backup-eligibility",
    "Auto-Import Strategy ({hub})": "preflight-auto-import-{hub}",
    "BackupStorageLocation ({hub})": "preflight-backup-storage-location-{hub}",
    "Cluster CLI": "preflight-tooling-cluster-cli",
    "ClusterDeployment preserveOnDelete": "preflight-clusterdeployments-preserve-on-delete",
    "Clusters imported after backup": "preflight-managed-clusters-after-latest-backup",
    "DataProtectionApplication ({hub})": "preflight-dpa-{hub}",
    "ManagedCluster inventory": "preflight-managed-cluster-inventory",
    "ManagedClusters in backup": "preflight-managed-clusters-backup-completed",
    "OADP operator ({hub})": "preflight-oadp-{hub}",
    "Observability object storage secret": "preflight-observability-object-storage-secret",
    "Passive sync restore": "preflight-passive-restore-secondary",
    "RBAC Permissions (import Secret read)": "preflight-rbac-import-secret-read",
    "RBAC Permissions (managed clusters)": "preflight-rbac-managed-clusters",
    "Token Expiration ({hub})": "preflight-kubeconfig-{hub}-token-expiry",
    "jq availability": "preflight-tooling-jq",
    # The collection splits these checks differently.
    "ACM Observability": "preflight-acm-observability",
    "ACM version ({hub})": "preflight-acm-version-{hub}",
    "Backup status": "preflight-backup-status",
    "BackupSchedule configuration": "preflight-backup-schedule-configuration",
    "Namespace {namespace} ({hub})": "preflight-namespace-{namespace}-{hub}",
    "RBAC Permissions": "preflight-rbac-permissions",
    # Only Python has these checks.
    "Kubeconfig User Names": "preflight-kubeconfig-user-names",
    "Kubeconfig load": "preflight-kubeconfig-load",
}
PREFLIGHT_RESULT_IDS = {
    check.format(hub=hub, namespace=namespace): result_id.format(hub=hub, namespace=namespace)
    for check, result_id in _PREFLIGHT_RESULT_ID_ROWS.items()
    for hub in ("primary", "secondary")
    for namespace in (ACM_NAMESPACE, BACKUP_NAMESPACE)
}
# Prefix for a check with no row: the report is still written, and the ID cannot equal a mapped one.
PREFLIGHT_UNMAPPED_RESULT_ID_PREFIX = "preflight-unmapped-"

# Argo CD validation messages
ARGOCD_RESUME_ON_FAILURE_REQUIRES_MANAGE_MESSAGE = "--argocd-resume-on-failure requires --argocd-manage"
ARGOCD_RESUME_ON_FAILURE_CONFLICTS_RESUME_ONLY_MESSAGE = (
    "--argocd-resume-on-failure cannot be used with --argocd-resume-only"
)
ARGOCD_RESUME_ON_FAILURE_CONFLICTS_VALIDATE_ONLY_MESSAGE = (
    "--argocd-resume-on-failure cannot be used with --validate-only"
)

# Stale state detection threshold (default: 6 hours)
# Can be overridden via ACM_SWITCHOVER_STALE_HOURS environment variable
DEFAULT_STALE_STATE_THRESHOLD_HOURS = 6
_MAX_STALE_HOURS = 8760  # 1 year - reasonable upper bound
try:
    _env_stale_hours = os.environ.get("ACM_SWITCHOVER_STALE_HOURS")
    if _env_stale_hours is not None:
        _hours_value = float(_env_stale_hours)
        if not math.isfinite(_hours_value):
            raise ValueError("ACM_SWITCHOVER_STALE_HOURS must be finite")
        if _hours_value <= 0:
            raise ValueError("ACM_SWITCHOVER_STALE_HOURS must be positive")
        if _hours_value > _MAX_STALE_HOURS:
            raise ValueError("ACM_SWITCHOVER_STALE_HOURS exceeds maximum")
        STALE_STATE_THRESHOLD = int(_hours_value * 3600)
    else:
        STALE_STATE_THRESHOLD = DEFAULT_STALE_STATE_THRESHOLD_HOURS * 3600
except (ValueError, TypeError, OverflowError) as e:
    logging.getLogger(__name__).warning(
        "Warning: Invalid value for ACM_SWITCHOVER_STALE_HOURS: %s. Using default %s hours.",
        e,
        DEFAULT_STALE_STATE_THRESHOLD_HOURS,
    )
    STALE_STATE_THRESHOLD = DEFAULT_STALE_STATE_THRESHOLD_HOURS * 3600

# Backup verification settings
BACKUP_VERIFY_TIMEOUT = 600
BACKUP_POLL_INTERVAL = 30
BACKUP_INTEGRITY_MAX_AGE_SECONDS = 600
# Velero Backup phases that are not finished but can still reach Completed. Upstream
# backup_types.go was reviewed at v1.18.4 (OADP 1.6); tests/fixtures/velero_backup_phases.json
# records it, and tests/test_velero_backup_phase_parity.py holds every form factor's copy to it.
VELERO_BACKUP_IN_FLIGHT_PHASES = (
    "New",
    "Queued",
    "ReadyToStart",
    "InProgress",
    "WaitingForPluginOperations",
    "Finalizing",
)
ACM_BACKUP_SCHEDULE_TYPE_LABEL = f"{CLUSTER_BACKUP_API_GROUP}/backup-schedule-type"
ACM_BACKUP_SCHEDULE_TYPES = frozenset({"managedClusters", "credentials", "resources"})
ACM_BACKUP_NAME_RE = re.compile(r"^acm-(managed-clusters|credentials|resources)-")

# MultiClusterHub verification settings
MCH_VERIFY_TIMEOUT = 600
MCH_VERIFY_INTERVAL = 10

# BackupSchedule deletion wait (for recreation)
BACKUP_SCHEDULE_DELETE_TIMEOUT = 30
BACKUP_SCHEDULE_DELETE_INTERVAL = 2

# Thanos scale-down wait
THANOS_SCALE_DOWN_WAIT = 5

# Initial cluster connection wait timeout
INITIAL_CLUSTER_WAIT_TIMEOUT = 120

# Pod readiness tolerance (allow 20% pods not ready)
POD_READINESS_TOLERANCE = 0.8

# Python CLI report artifact schema
REPORT_SCHEMA_VERSION = "1.0"
REPORT_SOURCE_PYTHON_CLI = "python-cli"
REPORT_TYPE_PREFLIGHT = "preflight"
REPORT_TYPE_DECOMMISSION = "decommission"
REPORT_TYPE_RESTORE = "restore"
REPORT_TYPE_SWITCHOVER = "switchover"
REPORT_FILENAME_PREFLIGHT = "preflight-report.json"
REPORT_FILENAME_DECOMMISSION = "decommission-report.json"
REPORT_FILENAME_RESTORE_ONLY = "restore-only-report.json"
REPORT_FILENAME_SWITCHOVER = "switchover-report.json"
REPORT_PHASE_PREFLIGHT = "preflight"
# Report status value, not a password.
REPORT_STATUS_PASS = "pass"  # nosec B105
REPORT_STATUS_FAIL = "fail"
REPORT_SEVERITY_CRITICAL = "critical"
REPORT_SEVERITY_WARNING = "warning"
REPORT_DEFAULT_CHECK = "validation"

# Release-tooling capture sanitization
CAPTURE_REDACTION_REJECTED_MESSAGE = "Captured output was rejected by the sanitizer"

# R4-03 strict-read reason codes
STRICT_READ_REASON_KIND_NOT_SERVED = "kind_not_served"
STRICT_READ_REASON_NAMESPACE_NOT_FOUND = "namespace_not_found"
STRICT_READ_REASON_OBJECT_NOT_FOUND = "object_not_found"
STRICT_READ_REASON_DISCOVERY_UNVERIFIABLE = "discovery_unverifiable"
STRICT_READ_REASON_INVENTORY_INCOMPLETE = "inventory_incomplete"
STRICT_READ_REASON_MALFORMED_RESPONSE = "malformed_response"
STRICT_READ_REASON_READ_FAILED = "read_failed"

# R4-03 destination-observability gate reason codes (July section 4, plan C5).
# Mirrored verbatim in the collection; tests/test_constants_parity.py holds them equal.
# The two destination reasons are never conflated: they demand different operator
# responses, and only the proven-absent one is acknowledgeable.
GATE_REASON_DESTINATION_ABSENT = "destination_observability_absent"
GATE_REASON_DESTINATION_UNVERIFIABLE = "destination_observability_unverifiable"
GATE_REASON_SOURCE_UNVERIFIABLE = "source_observability_unverifiable"
GATE_REASON_SOURCE_AMBIGUOUS = "source_observability_ambiguous"
GATE_REASON_ACK_NOT_APPLICABLE = "acknowledgement_not_applicable"

# R4-03 strict-read bounds
STRICT_READ_PAGE_LIMIT = 500
STRICT_READ_MAX_PAGES = 100
STRICT_READ_MAX_RESTARTS = 1

# R4-03 decommission teardown records (plan §10.2.2, §10.2.3).
# The MCH operator identity is discovered through the OLM CSV that owns the
# MultiClusterHub CRD, then through that CSV's install-strategy Deployment.
OPERATOR_IDENTITY_DISCOVERY_METHOD = "olm_csv_owned_mch_crd_install_deployment_v1"
OPERATOR_IDENTITY_UNAVAILABLE_REASONS = (
    "csv_absent",
    "csv_ambiguous",
    "csv_not_succeeded",
    "csv_owned_crd_mismatch",
    "install_deployment_absent",
    "install_deployment_ambiguous",
    "deployment_read_failed",
    "deployment_identity_incomplete",
)

# R4-03 OLM ClusterServiceVersion API coordinates for operator-identity capture
# (plan §11C.2, task E2). Mirrored in the collection's
# ansible_collections/tomazb/acm_switchover/plugins/module_utils/constants.py and
# pinned for parity by CONSTANT_PAIRS in tests/test_constants_parity.py.
CSV_API_GROUP = "operators.coreos.com"
CSV_API_VERSION = "v1alpha1"
CSV_PLURAL = "clusterserviceversions"
CSV_PHASE_SUCCEEDED = "Succeeded"
CSV_INSTALL_STRATEGY_DEPLOYMENT = "deployment"

# R4-03 MCH owner-chain classification (plan §11C.1). Reason codes for how a Pod in
# the MultiClusterHub operator's namespace relates to the recorded operator Deployment.
# ACM_OPERATOR_POD_PREFIX (above) is a supplementary diagnostic only, never proof of
# ownership; the owner-chain walk is authoritative.
POD_CLASSIFICATION_OPERATOR_OWNED = "operator_owned"
POD_CLASSIFICATION_DRAIN_BLOCKING = "drain_blocking"
POD_CLASSIFICATION_IDENTITY_UNAVAILABLE = "operator_identity_unavailable"
POD_CLASSIFICATION_IDENTITY_INCONSISTENT = "operator_identity_inconsistent"
