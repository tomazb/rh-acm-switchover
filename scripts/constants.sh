#!/bin/bash
#
# Constants for ACM Switchover Scripts
#
# This file contains shared constants used by preflight-check.sh and postflight-check.sh.
# Sourcing this file ensures consistency across scripts.

# =============================================================================
# Script Version
# =============================================================================
# Version format: MAJOR.MINOR.PATCH
# - MAJOR: Breaking changes to script behavior or output format
# - MINOR: New features, new checks, significant improvements
# - PATCH: Bug fixes, minor improvements
export SCRIPT_VERSION="1.7.10"
export SCRIPT_VERSION_DATE="2026-05-12"

# Namespaces
export ACM_NAMESPACE="open-cluster-management"
export BACKUP_NAMESPACE="open-cluster-management-backup"
export OBSERVABILITY_NAMESPACE="open-cluster-management-observability"
# Managed cluster agent namespace (on spoke clusters)
export MANAGED_CLUSTER_AGENT_NAMESPACE="open-cluster-management-agent"
# Observability addon namespace (on spoke clusters)
export OBSERVABILITY_ADDON_NAMESPACE="open-cluster-management-addon-observability"

# Resource Names
export MCH_NAME="multiclusterhub" # Default MCH name, though scripts often find it dynamically
export LOCAL_CLUSTER_NAME="local-cluster"
export THANOS_OBJECT_STORAGE_SECRET="thanos-object-storage"

# Secret names for managed cluster bootstrap
export HUB_KUBECONFIG_SECRET="hub-kubeconfig-secret"
export BOOTSTRAP_KUBECONFIG_SECRET="bootstrap-hub-kubeconfig"

# Observability Pods (Prefixes)
export OBS_GRAFANA_POD="observability-grafana"
export OBS_API_POD="observability-observatorium-api"
export OBS_THANOS_QUERY_POD="observability-thanos-query"
export OBS_THANOS_COMPACT_POD="observability-thanos-compact"

# Backup/Restore
# Note: BackupSchedule and DataProtectionApplication names are often dynamic or specific to environment,
# but we can define defaults or common patterns here if needed.
# Currently scripts detect some of these dynamically.
export RESTORE_PASSIVE_SYNC_NAME="restore-acm-passive-sync"
export VELERO_DEPLOYMENT="deployment/velero"

# =============================================================================
# Fully Qualified API Resource Types
# =============================================================================
# Use these constants instead of short names to avoid ambiguity
# and ensure consistency with the runbook documentation.

# ACM Resources
export RES_MCH="multiclusterhub.operator.open-cluster-management.io"
export RES_MCO="multiclusterobservability.observability.open-cluster-management.io"
export RES_MANAGED_CLUSTER="managedcluster.cluster.open-cluster-management.io"
export RES_BACKUP_SCHEDULE="backupschedule.cluster.open-cluster-management.io"
export RES_RESTORE="restore.cluster.open-cluster-management.io"

# Velero/OADP Resources
export RES_DPA="dataprotectionapplication.oadp.openshift.io"
export RES_BSL="backupstoragelocation.velero.io"
export RES_BACKUP="backup.velero.io"

# Hive Resources
export RES_CLUSTER_DEPLOYMENT="clusterdeployment.hive.openshift.io"

# ACM minors with a pinned controller contract, in table order. Mirrors the keys of
# ACM_MINOR_CONTRACTS in lib/migration_evidence.py (and the collection's copy); the
# Python CLI and the collection refuse any other minor at preflight with unknown_acm_minor.
# tests/test_preflight_acm_minor_parity.py fails when this list and the table drift.
export ACM_CONTRACT_MINORS="2.12 2.13 2.14 2.15 2.16 2.17"

# Auto-Import Strategy (ACM 2.14+)
export MCE_NAMESPACE="multicluster-engine"
export IMPORT_CONTROLLER_CONFIGMAP="import-controller-config"
export AUTO_IMPORT_STRATEGY_KEY="autoImportStrategy"
export AUTO_IMPORT_STRATEGY_DEFAULT="ImportOnly"
export AUTO_IMPORT_STRATEGY_SYNC="ImportAndSync"
export AUTO_IMPORT_STRATEGY_DOC_URL="https://docs.redhat.com/en/documentation/red_hat_advanced_cluster_management_for_kubernetes/2.14/html-single/clusters/index#custom-auto-import-strat"

# RBAC Constants
export SWITCHOVER_NAMESPACE="acm-switchover"
export OPERATOR_SA="acm-switchover-operator"
export VALIDATOR_SA="acm-switchover-validator"
export DEFAULT_TOKEN_DURATION="24h"

# Managed Cluster Constants
# Used when generating kubeconfigs for managed clusters (--managed-cluster flag)
export MANAGED_CLUSTER_NAMESPACE="open-cluster-management-agent"
export MANAGED_CLUSTER_SA="klusterlet"

# Timeouts / Thresholds (can be overridden via environment variables)
export RESTORE_AGE_WARNING_SECONDS="${RESTORE_AGE_WARNING_SECONDS:-3600}" # 1 hour
export BACKUP_IN_PROGRESS_WAIT_SECONDS="${BACKUP_IN_PROGRESS_WAIT_SECONDS:-600}" # 10 minutes
export BACKUP_IN_PROGRESS_POLL_SECONDS="${BACKUP_IN_PROGRESS_POLL_SECONDS:-30}"
# Velero Backup phases that are not finished but can still reach Completed (upstream v1.18.4,
# OADP 1.6). Mirrors VELERO_BACKUP_IN_FLIGHT_PHASES in lib/constants.py; held equal by
# tests/test_velero_backup_phase_parity.py. Not an operator setting.
export VELERO_BACKUP_IN_FLIGHT_PHASES="New Queued ReadyToStart InProgress WaitingForPluginOperations Finalizing"
export BACKUP_AGE_MAX_SECONDS="${BACKUP_AGE_MAX_SECONDS:-600}" # 10 minutes

# Exit Codes
export EXIT_SUCCESS=0
export EXIT_FAILURE=1
export EXIT_INVALID_ARGS=2
