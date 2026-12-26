#!/bin/bash
#
# Common Library for ACM Switchover Scripts
#
# This file contains shared functions and variables used by preflight-check.sh
# and postflight-check.sh. Sourcing this file ensures consistency and reduces
# code duplication across scripts.
#
# Usage:
#   source "${SCRIPT_DIR}/lib-common.sh"

# Prevent multiple sourcing
if [[ -n "${_LIB_COMMON_LOADED:-}" ]]; then
    return 0
fi
_LIB_COMMON_LOADED=1

if (( ${BASH_VERSINFO[0]:-0} < 4 )); then
    echo "Error: ACM switchover scripts require Bash 4 or newer." >&2
    return 1 2>/dev/null || exit 1
fi

# =============================================================================
# Colors for output
# =============================================================================
RED='\033[0;31m'
GREEN='\033[0;32m'
YELLOW='\033[1;33m'
BLUE='\033[0;34m'
GRAY='\033[0;90m'
NC='\033[0m' # No Color

# =============================================================================
# Counters
# =============================================================================
TOTAL_CHECKS=0
PASSED_CHECKS=0
FAILED_CHECKS=0
WARNING_CHECKS=0

# =============================================================================
# Arrays to store messages
# =============================================================================
FAILED_MESSAGES=()
WARNING_MESSAGES=()

# =============================================================================
# Version Display
# =============================================================================

# Print script version and name
# Usage: print_script_version "script-name"
# Example: print_script_version "preflight-check"
print_script_version() {
    local script_name="${1:-script}"
    echo -e "${GRAY}${script_name} v${SCRIPT_VERSION} (${SCRIPT_VERSION_DATE})${NC}"
}

# Print version info in a banner format (for script headers)
# Usage: print_version_banner "Script Title"
print_version_banner() {
    local title="$1"
    echo ""
    echo "╔════════════════════════════════════════════════════════════╗"
    echo "║   $title"
    printf "║   %-57s ║\n" "Version: ${SCRIPT_VERSION} (${SCRIPT_VERSION_DATE})"
    echo "╚════════════════════════════════════════════════════════════╝"
}

# =============================================================================
# Helper Functions
# =============================================================================

# Derive approximate schedule interval (seconds) from a cron expression.
# Mirrors the Python _parse_cron_interval_seconds implementation in modules/finalization.py
_derive_backup_interval_seconds() {
    local cron_expr="$1"
    local minute hour dom month dow

    # Split into 5 fields; if not exactly 5, bail out
    read -r minute hour dom month dow <<<"$cron_expr" || return 0
    if [[ -z "$dow" ]]; then
        echo ""
        return 0
    fi

    _parse_every_field() {
        local field="$1"
        if [[ "$field" =~ ^\*/([0-9]+)$ ]]; then
            local value="${BASH_REMATCH[1]}"
            if (( value > 0 )); then
                echo "$value"
                return 0
            fi
        fi
        echo ""
        return 0
    }

    _is_number_field() {
        [[ "$1" =~ ^[0-9]+$ ]]
    }

    local every_minute every_hour every_day

    every_minute=$(_parse_every_field "$minute")
    if [[ -n "$every_minute" && "$hour" == "*" && "$dom" == "*" && "$month" == "*" && "$dow" == "*" ]]; then
        echo $(( every_minute * 60 ))
        return 0
    fi

    every_hour=$(_parse_every_field "$hour")
    if [[ -n "$every_hour" && "$dom" == "*" && "$month" == "*" && "$dow" == "*" ]] && _is_number_field "$minute"; then
        echo $(( every_hour * 3600 ))
        return 0
    fi

    if [[ "$hour" == "*" && "$dom" == "*" && "$month" == "*" && "$dow" == "*" ]] && _is_number_field "$minute"; then
        echo 3600
        return 0
    fi

    every_day=$(_parse_every_field "$dom")
    if [[ -n "$every_day" && "$month" == "*" && "$dow" == "*" ]] && _is_number_field "$minute" && _is_number_field "$hour"; then
        echo $(( every_day * 86400 ))
        return 0
    fi

    if [[ "$dom" == "*" && "$month" == "*" && "$dow" == "*" ]] && _is_number_field "$minute" && _is_number_field "$hour"; then
        echo 86400
        return 0
    fi

    if [[ "$dom" == "*" && "$month" == "*" ]] && _is_number_field "$minute" && _is_number_field "$hour" && [[ "$dow" =~ ^[0-9]+$ ]]; then
        echo $(( 7 * 86400 ))
        return 0
    fi

    if _is_number_field "$minute" && _is_number_field "$hour" && [[ "$dom" =~ ^[0-9]+$ ]] && [[ "$month" == "*" && "$dow" == "*" ]]; then
        echo $(( 30 * 86400 ))
        return 0
    fi

    echo ""
}

# Record a passing check
# Usage: check_pass "Check description"
check_pass() {
    ((TOTAL_CHECKS++)) || true
    ((PASSED_CHECKS++)) || true
    echo -e "${GREEN}✓${NC} $1"
}

# Record a failing check
# Usage: check_fail "Check description"
check_fail() {
    ((TOTAL_CHECKS++)) || true
    ((FAILED_CHECKS++)) || true
    FAILED_MESSAGES+=("$1")
    echo -e "${RED}✗${NC} $1"
}

# Record a warning
# Usage: check_warn "Check description"
check_warn() {
    ((TOTAL_CHECKS++)) || true
    ((WARNING_CHECKS++)) || true
    WARNING_MESSAGES+=("$1")
    echo -e "${YELLOW}⚠${NC} $1"
}

# Print a section header
# Usage: section_header "Section Title"
section_header() {
    echo ""
    echo -e "${BLUE}━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━${NC}"
    echo -e "${BLUE}$1${NC}"
    echo -e "${BLUE}━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━${NC}"
}

# =============================================================================
# CLI Detection
# =============================================================================

# Detect and configure the cluster CLI (oc or kubectl) and jq
# Sets: CLUSTER_CLI_BIN, CLUSTER_CLI_NAME
# Defines: oc() function alias if using kubectl
# Usage: detect_cluster_cli
detect_cluster_cli() {
    CLUSTER_CLI_BIN=""
    CLUSTER_CLI_NAME=""

    if command -v oc &> /dev/null; then
        CLUSTER_CLI_BIN="oc"
        CLUSTER_CLI_NAME="OpenShift CLI (oc)"
        check_pass "$CLUSTER_CLI_NAME is installed"
    elif command -v kubectl &> /dev/null; then
        CLUSTER_CLI_BIN="kubectl"
        CLUSTER_CLI_NAME="Kubernetes CLI (kubectl)"
        # Provide oc alias so the rest of the script can keep using oc invocations
        # Note: Using "$@" is safe against shell injection because it correctly
        # preserves each argument as a separate string, preventing the shell from
        # interpreting metacharacters within them.
        oc() {
            kubectl "$@"
        }
        check_pass "$CLUSTER_CLI_NAME is installed"
    else
        check_fail "Neither oc nor kubectl CLI found"
    fi

    # Check for jq (required for JSON processing)
    if command -v jq &> /dev/null; then
        check_pass "jq is installed"
    else
        check_fail "jq not found (required for JSON processing)"
    fi

    # Print CLI info if available
    if [[ -n "$CLUSTER_CLI_BIN" ]]; then
        echo "Using CLI: $CLUSTER_CLI_NAME ($(command -v "$CLUSTER_CLI_BIN"))"
    fi
}

# =============================================================================
# Auto-Import Strategy Helpers (ACM 2.14+)
# =============================================================================

# Get the autoImportStrategy value from a hub
# Returns: "ImportOnly", "ImportAndSync", "default" (if not configured), or "error"
# Usage: get_auto_import_strategy "$CONTEXT"
get_auto_import_strategy() {
    local context="$1"
    local output
    local exit_code
    
    # Attempt to get the configmap, capturing stdout and stderr together
    output=$(oc --context="$context" get configmap "$IMPORT_CONTROLLER_CONFIGMAP" -n "$MCE_NAMESPACE" \
        -o jsonpath="{.data.${AUTO_IMPORT_STRATEGY_KEY}}" 2>&1)
    exit_code=$?
    
    if [[ $exit_code -ne 0 ]]; then
        if [[ "$output" == *"NotFound"* ]]; then
            # ConfigMap doesn't exist, which is a valid "default" state
            echo "default"
            return 0
        else
            # A different error occurred (e.g., connection refused)
            echo "error"
            echo "$output" >&2
            # Avoid aborting callers that use set -e and command substitution
            return 0
        fi
    fi
    
    if [[ -z "$output" ]]; then
        # ConfigMap exists but the key is missing or empty
        echo "default"
    else
        echo "$output"
    fi

    return 0
}

# Check if ACM version is 2.14 or higher
# Usage: is_acm_214_or_higher "$VERSION"
# Returns 0 (true) if version >= 2.14, 1 (false) otherwise
is_acm_214_or_higher() {
    local version="$1"
    
    # Extract major and minor version (e.g., "2.14.0" -> major=2, minor=14)
    local major minor
    major=$(echo "$version" | cut -d'.' -f1)
    minor=$(echo "$version" | cut -d'.' -f2)
    
    # Handle unknown versions
    if [[ -z "$major" ]] || [[ -z "$minor" ]]; then
        return 1
    fi

    # Validate that major and minor are numeric
    if ! [[ "$major" =~ ^[0-9]+$ ]] || ! [[ "$minor" =~ ^[0-9]+$ ]]; then
        return 1
    fi
    
    # Check if version is 2.14 or higher
    if [[ "$major" -gt 2 ]] || { [[ "$major" -eq 2 ]] && [[ "$minor" -ge 14 ]]; }; then
        return 0
    else
        return 1
    fi
}

# Print the ACM minor (major.minor) of a version string, mirroring the Python CLI's
# parse_acm_version (e.g. "2.14.3-rc1" -> "2.14"). Returns 1 when it does not parse.
# Usage: acm_minor_of_version "$VERSION"
acm_minor_of_version() {
    local version="$1"
    local pattern='^[[:space:]]*([0-9]+)\.([0-9]+)(\.[0-9]+)?([-+][A-Za-z0-9][A-Za-z0-9.+-]*)?[[:space:]]*$'
    if [[ "$version" =~ $pattern ]]; then
        echo "$((10#${BASH_REMATCH[1]})).$((10#${BASH_REMATCH[2]}))"
        return 0
    fi
    return 1
}

# Check whether an ACM version's minor has a pinned controller contract, i.e. is listed in
# ACM_CONTRACT_MINORS (constants.sh). An unparseable version has none.
# Usage: acm_version_has_contract "$VERSION"
# Returns 0 (true) when the minor is accepted, 1 (false) otherwise
acm_version_has_contract() {
    local minor
    minor=$(acm_minor_of_version "$1") || return 1
    [[ " $ACM_CONTRACT_MINORS " == *" $minor "* ]]
}

# Check whether a Velero Backup phase is in flight: not finished, and able to reach Completed.
# The list is VELERO_BACKUP_IN_FLIGHT_PHASES (constants.sh). Empty and unknown phases are not.
# Usage: velero_backup_phase_in_flight "$PHASE"
# Returns 0 (true) for an in-flight phase, 1 (false) otherwise
velero_backup_phase_in_flight() {
    local phase
    for phase in $VELERO_BACKUP_IN_FLIGHT_PHASES; do
        if [[ "$1" == "$phase" ]]; then
            return 0
        fi
    done
    return 1
}

# List the Velero Backups that are still in flight on a hub, in one LIST. A JSONPath filter
# takes a single comparison, so the phase is chosen here rather than in the query.
# Usage: list_in_flight_velero_backups "$CONTEXT"
# Prints the in-flight Backup names separated by spaces (nothing when there are none).
# Returns non-zero, with the CLI's stderr untouched, when the LIST fails.
list_in_flight_velero_backups() {
    local ctx="$1" listing name phase
    local -a names=()
    listing=$("$CLUSTER_CLI_BIN" --context="$ctx" get "$RES_BACKUP" -n "$BACKUP_NAMESPACE" \
        -o jsonpath='{range .items[*]}{.metadata.name}{"\t"}{.status.phase}{"\n"}{end}') || return 1
    while IFS=$'\t' read -r name phase; do
        if [[ -n "$name" ]] && velero_backup_phase_in_flight "$phase"; then
            names+=("$name")
        fi
    done <<< "$listing"
    echo "${names[*]:-}"
}

# =============================================================================
# Managed Cluster Helpers
# =============================================================================

# Get total managed cluster count (excluding local-cluster)
# Usage: get_total_mc_count "$CONTEXT"
# Note: Returns 0 if ManagedCluster CRD doesn't exist or permissions are lacking
get_total_mc_count() {
    local ctx="$1"
    local count
    
    count=$("$CLUSTER_CLI_BIN" --context="$ctx" get $RES_MANAGED_CLUSTER --no-headers 2>/dev/null | \
        grep -v "$LOCAL_CLUSTER_NAME" | wc -l || echo "0")
    
    # Trim whitespace and ensure numeric
    count=$(echo "$count" | tr -d '[:space:]')
    echo "${count:-0}"
}

# Get count of available (connected) managed clusters (excluding local-cluster)
# Usage: get_available_mc_count "$CONTEXT"
# Note: Returns 0 if ManagedCluster CRD doesn't exist or permissions are lacking
get_available_mc_count() {
    local ctx="$1"
    local count
    
    count=$("$CLUSTER_CLI_BIN" --context="$ctx" get $RES_MANAGED_CLUSTER -o json 2>/dev/null | \
        jq -r --arg LOCAL "$LOCAL_CLUSTER_NAME" \
        '[.items[] | select(.metadata.name != $LOCAL) | select(.status.conditions[]? | select(.type=="ManagedClusterConditionAvailable" and .status=="True"))] | length' \
        2>/dev/null || echo "0")
    
    # Trim whitespace and ensure numeric
    count=$(echo "$count" | tr -d '[:space:]')
    echo "${count:-0}"
}

# Get BackupSchedule state
# Returns: "active", "paused", "collision", "none", or "error"
get_backup_schedule_state() {
    local ctx="$1"
    
    local schedule_name
    schedule_name=$("$CLUSTER_CLI_BIN" --context="$ctx" get $RES_BACKUP_SCHEDULE -n "$BACKUP_NAMESPACE" \
        -o jsonpath='{.items[0].metadata.name}' 2>/dev/null || echo "")
    
    if [[ -z "$schedule_name" ]]; then
        echo "none"
        return
    fi
    
    local paused
    paused=$("$CLUSTER_CLI_BIN" --context="$ctx" get $RES_BACKUP_SCHEDULE "$schedule_name" -n "$BACKUP_NAMESPACE" \
        -o jsonpath='{.spec.paused}' 2>/dev/null || echo "")
    
    local phase
    phase=$("$CLUSTER_CLI_BIN" --context="$ctx" get $RES_BACKUP_SCHEDULE "$schedule_name" -n "$BACKUP_NAMESPACE" \
        -o jsonpath='{.status.phase}' 2>/dev/null || echo "")
    
    if [[ "$phase" == "BackupCollision" ]]; then
        echo "collision"
    elif [[ "$paused" == "true" ]]; then
        echo "paused"
    elif [[ "$phase" == "Enabled" ]]; then
        echo "active"
    else
        # Return the phase directly for other states
        echo "${phase:-error}"
    fi
}

# Print a hub summary card (similar to discover-hub.sh output)
# Usage: print_hub_summary "$CONTEXT" "$VERSION" "$ROLE" "$AVAILABLE_MC" "$TOTAL_MC" "$STATE_DESC"
print_hub_summary() {
    local ctx="$1"
    local version="$2"
    local role="$3"
    local available_mc="$4"
    local total_mc="$5"
    local state_desc="$6"
    
    # Color based on role
    local role_color="$NC"
    case "$role" in
        primary)
            role_color="$GREEN"
            ;;
        secondary)
            role_color="$BLUE"
            ;;
        standby|old-primary)
            role_color="$YELLOW"
            ;;
        *)
            role_color="$NC"
            ;;
    esac
    
    # Color for cluster counts
    local cluster_color="$GREEN"
    if [[ "$available_mc" -lt "$total_mc" ]]; then
        cluster_color="$YELLOW"
    fi
    if [[ "$available_mc" -eq 0 ]] && [[ "$total_mc" -gt 0 ]]; then
        cluster_color="$RED"
    fi
    
    echo ""
    echo -e "  ${role_color}●${NC} ${BLUE}$ctx${NC}"
    echo -e "    Role:     ${role_color}$role${NC}"
    echo -e "    Version:  $version"
    echo -e "    Clusters: ${cluster_color}${available_mc}/${total_mc}${NC} (available/total)"
    if [[ -n "$state_desc" ]]; then
        echo -e "    State:    $state_desc"
    fi
}

# =============================================================================
# Observability Helpers
# =============================================================================

# Get count of running pods matching a label or name prefix
# Usage: get_running_pod_count "$CONTEXT" "$NAMESPACE" "$LABEL" "$NAME_PREFIX"
# Returns the count of running pods (0 if none found)
get_running_pod_count() {
    local ctx="$1"
    local namespace="$2"
    local label="$3"
    local name_prefix="$4"
    local count=0

    # Try by label first
    if [[ -n "$label" ]]; then
        count=$("$CLUSTER_CLI_BIN" --context="$ctx" get pods -n "$namespace" -l "$label" --no-headers 2>/dev/null | grep -c "Running" || true)
    fi

    # Fallback to name prefix if label check returns 0
    if [[ $count -eq 0 ]] && [[ -n "$name_prefix" ]]; then
        count=$("$CLUSTER_CLI_BIN" --context="$ctx" get pods -n "$namespace" --no-headers 2>/dev/null | grep "^${name_prefix}" | grep -c "Running" || true)
    fi

    echo "${count:-0}"
}

# Get count of all pods (any state) matching a label or name prefix
# Usage: get_pod_count "$CONTEXT" "$NAMESPACE" "$LABEL" "$NAME_PREFIX" [stderr_file]
# With a stderr file, preserve oc's diagnostic and return its failure status.
# Without one, keep the advisory count behavior for preflight.
# Use this for scale-down validation where any pod (Running, Pending, etc) indicates not scaled to 0
get_pod_count() {
    local ctx="$1"
    local namespace="$2"
    local label="$3"
    local name_prefix="$4"
    local stderr_file="${5:-}"
    local pods rc=0
    local count=0

    # Try by label first
    if [[ -n "$label" ]]; then
        pods=$("$CLUSTER_CLI_BIN" --context="$ctx" get pods -n "$namespace" -l "$label" --no-headers 2>"${stderr_file:-/dev/null}") || rc=$?
        if [[ -n "$stderr_file" && $rc -ne 0 ]]; then
            return "$rc"
        fi
        if [[ -n "$pods" ]]; then
            count=$(wc -l <<< "$pods")
        fi
    fi

    # Fallback to name prefix if label check returns 0
    if [[ $count -eq 0 ]] && [[ -n "$name_prefix" ]]; then
        rc=0
        pods=$("$CLUSTER_CLI_BIN" --context="$ctx" get pods -n "$namespace" --no-headers 2>"${stderr_file:-/dev/null}") || rc=$?
        if [[ -n "$stderr_file" && $rc -ne 0 ]]; then
            return "$rc"
        fi
        count=$(grep -c "^${name_prefix}" <<< "$pods" || true)
    fi

    echo "${count:-0}"
}

# =============================================================================
# Cluster Health Helpers
# =============================================================================

# Check ClusterOperators health on a given context
# Usage: check_cluster_operators "$CONTEXT" "Hub name"
# Returns 0 on success, sets check_pass/check_fail/check_warn as appropriate
check_cluster_operators() {
    local ctx="$1"
    local hub_name="$2"
    local co_json

    co_json=$("$CLUSTER_CLI_BIN" --context="$ctx" get clusteroperators -o json 2>/dev/null || true)
    if [[ -z "$co_json" ]]; then
        check_pass "$hub_name: ClusterOperators not available (non-OpenShift cluster or insufficient permissions)"
        return 0
    fi

    local co_output
    co_output=$(echo "$co_json" | jq -r '.items[] | .metadata.name' 2>/dev/null || true)
    if [[ -z "$co_output" ]]; then
        check_pass "$hub_name: ClusterOperators not available (non-OpenShift cluster or insufficient permissions)"
        return 0
    fi

    local co_total co_degraded co_unavailable
    co_total=$(echo "$co_output" | wc -l)
    co_degraded=$(echo "$co_json" | jq -r '.items[] | select(.status.conditions[]? | select(.type=="Degraded" and .status=="True")) | .metadata.name' 2>/dev/null | wc -l || true)
    co_unavailable=$(echo "$co_json" | jq -r '.items[] | select(.status.conditions[]? | select(.type=="Available" and .status=="False")) | .metadata.name' 2>/dev/null | wc -l || true)

    if [[ $co_degraded -eq 0 ]] && [[ $co_unavailable -eq 0 ]]; then
        check_pass "$hub_name: All $co_total ClusterOperator(s) are healthy"
    else
        local unhealthy=$((co_degraded + co_unavailable))
        check_fail "$hub_name: $unhealthy ClusterOperator(s) are degraded or unavailable"
        local degraded_list
        degraded_list=$(echo "$co_json" | jq -r '.items[] | select(.status.conditions[]? | select(.type=="Degraded" and .status=="True")) | .metadata.name' 2>/dev/null || true)
        if [[ -n "$degraded_list" ]]; then
            echo -e "${RED}       Degraded operators: $(echo "$degraded_list" | tr '\n' ' ')${NC}"
        fi
    fi

    return 0
}

# Check ClusterVersion upgrade status on a given context
# Usage: check_cluster_upgrade_status "$CONTEXT" "Hub name"
check_cluster_upgrade_status() {
    local ctx="$1"
    local hub_name="$2"
    local cv_output

    cv_output=$("$CLUSTER_CLI_BIN" --context="$ctx" get clusterversion version -o json 2>/dev/null || true)
    if [[ -z "$cv_output" ]]; then
        check_pass "$hub_name: ClusterVersion not available (non-OpenShift cluster or insufficient permissions)"
        return 0
    fi

    local upgrading ocp_version
    upgrading=$(echo "$cv_output" | jq -r '.status.conditions[]? | select(.type=="Progressing" and .status=="True") | .message' || true)
    ocp_version=$(echo "$cv_output" | jq -r '.status.desired.version // "unknown"' || true)

    if [[ -n "$upgrading" && "$upgrading" != "null" ]]; then
        check_fail "$hub_name: Cluster upgrade in progress (version: $ocp_version)"
        echo -e "${RED}       Message: $upgrading${NC}"
    else
        check_pass "$hub_name: Cluster is stable (version: $ocp_version, no upgrade in progress)"
    fi

    return 0
}

# Check nodes health on a given context
# Usage: check_nodes "$CONTEXT" "Hub name"
# Note: Always returns 0 to prevent aborting the script (set -e), allowing remaining checks to run
check_nodes() {
    local context="$1"
    local hub_name="$2"
    local nodes_json
    local nodes_text
    local oc_stderr_file
    oc_stderr_file="$(mktemp)"

    if ! nodes_json=$("$CLUSTER_CLI_BIN" --context="$context" get nodes -o json 2>"$oc_stderr_file"); then
        local oc_error
        oc_error="$(<"$oc_stderr_file")"
        rm -f "$oc_stderr_file"

        if [[ -n "$oc_error" ]]; then
            check_fail "$hub_name: Could not retrieve nodes: $oc_error"
        else
            check_fail "$hub_name: Could not retrieve nodes (insufficient permissions or cluster issue)"
        fi
        return 0
    fi

    rm -f "$oc_stderr_file"
    
    if [[ -z "$nodes_json" ]]; then
        check_fail "$hub_name: Could not retrieve nodes (insufficient permissions or cluster issue)"
        return 0
    fi
    
    local total ready not_ready
    total=$(echo "$nodes_json" | jq -r '.items | length' 2>/dev/null || echo "")
    ready=$(echo "$nodes_json" | jq -r '[.items[] | select(.status.conditions[]? | select(.type=="Ready" and .status=="True"))] | length' 2>/dev/null || echo "")

    if [[ ! "$total" =~ ^[0-9]+$ ]] || [[ ! "$ready" =~ ^[0-9]+$ ]]; then
        nodes_text=$("$CLUSTER_CLI_BIN" --context="$context" get nodes --no-headers 2>/dev/null || true)
        if [[ -z "$nodes_text" ]]; then
            check_fail "$hub_name: Could not retrieve nodes (insufficient permissions or cluster issue)"
            return 0
        fi
        total=$(echo "$nodes_text" | sed '/^\s*$/d' | wc -l | tr -d ' ')
        ready=$(echo "$nodes_text" | grep -E '\bReady\b' | wc -l | tr -d ' ')
    fi

    not_ready=$((total - ready))
    
    if [[ $total -eq 0 ]]; then
        check_fail "$hub_name: Could not retrieve nodes (insufficient permissions or cluster issue)"
        return 0
    elif [[ $ready -eq $total ]]; then
        check_pass "$hub_name: All $total node(s) are Ready"
        return 0
    else
        check_fail "$hub_name: $not_ready of $total node(s) are not Ready"
        return 0
    fi
}

# =============================================================================
# Data Protection Helpers
# =============================================================================

# Check DataProtectionApplication status on a given context
# Usage: check_dpa_status "$CONTEXT" "Hub name"
check_dpa_status() {
    local ctx="$1"
    local hub_name="$2"

    local dpa_count
    dpa_count=$("$CLUSTER_CLI_BIN" --context="$ctx" get $RES_DPA -n "$BACKUP_NAMESPACE" --no-headers 2>/dev/null | wc -l || echo "0")
    
    if [[ $dpa_count -gt 0 ]]; then
        local dpa_name dpa_reconciled
        dpa_name=$("$CLUSTER_CLI_BIN" --context="$ctx" get $RES_DPA -n "$BACKUP_NAMESPACE" -o jsonpath='{.items[0].metadata.name}' 2>/dev/null || echo "")
        dpa_reconciled=$("$CLUSTER_CLI_BIN" --context="$ctx" get $RES_DPA "$dpa_name" -n "$BACKUP_NAMESPACE" -o jsonpath='{.status.conditions[?(@.type=="Reconciled")].status}' 2>/dev/null || echo "")
        
        if [[ "$dpa_reconciled" == "True" ]]; then
            check_pass "$hub_name: DataProtectionApplication '$dpa_name' is reconciled"
        else
            check_fail "$hub_name: DataProtectionApplication '$dpa_name' exists but not reconciled"
        fi
    else
        check_fail "$hub_name: No DataProtectionApplication found"
    fi
}

# Check BackupStorageLocation status on a given context
# Usage: check_bsl_status "$CONTEXT" "Hub name"
check_bsl_status() {
    local ctx="$1"
    local hub_name="$2"

    local bsl_count
    bsl_count=$("$CLUSTER_CLI_BIN" --context="$ctx" get $RES_BSL -n "$BACKUP_NAMESPACE" --no-headers 2>/dev/null | wc -l || echo "0")
    
    if [[ $bsl_count -gt 0 ]]; then
        local bsl_name bsl_phase
        bsl_name=$("$CLUSTER_CLI_BIN" --context="$ctx" get $RES_BSL -n "$BACKUP_NAMESPACE" -o jsonpath='{.items[0].metadata.name}' 2>/dev/null || echo "")
        bsl_phase=$("$CLUSTER_CLI_BIN" --context="$ctx" get $RES_BSL "$bsl_name" -n "$BACKUP_NAMESPACE" -o jsonpath='{.status.phase}' 2>/dev/null || echo "")
        
        if [[ "$bsl_phase" == "Available" ]]; then
            check_pass "$hub_name: BackupStorageLocation '$bsl_name' is Available"
        else
            check_fail "$hub_name: BackupStorageLocation '$bsl_name' phase is '$bsl_phase' (expected: Available)"
            echo -e "${RED}       Unavailable BSL means restores cannot proceed${NC}"
            
            local bsl_conditions
            bsl_conditions=$("$CLUSTER_CLI_BIN" --context="$ctx" get $RES_BSL "$bsl_name" -n "$BACKUP_NAMESPACE" -o json 2>/dev/null | \
                jq -r '.status.conditions // [] | map("\(.type)=\(.status) reason=\(.reason // "n/a") msg=\(.message // "n/a")") | join("; ")' || echo "")
            if [[ -n "$bsl_conditions" ]]; then
                echo -e "${RED}       BSL conditions: $bsl_conditions${NC}"
            else
                echo -e "${YELLOW}       BSL conditions: none reported${NC}"
            fi
        fi
    else
        check_fail "$hub_name: No BackupStorageLocation found"
    fi
}

# Check Velero pods on a given context
# Usage: check_velero_pods "$CONTEXT" "Hub name"
check_velero_pods() {
    local ctx="$1"
    local hub_name="$2"

    if "$CLUSTER_CLI_BIN" --context="$ctx" get namespace "$BACKUP_NAMESPACE" &> /dev/null; then
        local velero_pods
        velero_pods=$("$CLUSTER_CLI_BIN" --context="$ctx" get pods -n "$BACKUP_NAMESPACE" -l app.kubernetes.io/name=velero --no-headers 2>/dev/null | wc -l || echo "0")
        if [[ $velero_pods -gt 0 ]]; then
            check_pass "$hub_name: OADP operator installed ($velero_pods Velero pod(s))"
        else
            check_fail "$hub_name: OADP namespace exists but no Velero pods found"
        fi
    else
        check_fail "$hub_name: OADP operator not installed ($BACKUP_NAMESPACE namespace missing)"
    fi
}

# =============================================================================
# Timestamp Helpers
# =============================================================================

# Format age in seconds as human-readable string
# Usage: format_age_display SECONDS
# Returns: "30s", "5m", "2h30m", "3d12h"
format_age_display() {
    local age_seconds="$1"
    
    if [[ $age_seconds -lt 60 ]]; then
        echo "${age_seconds}s"
    elif [[ $age_seconds -lt 3600 ]]; then
        echo "$((age_seconds / 60))m"
    elif [[ $age_seconds -lt 86400 ]]; then
        local hours=$((age_seconds / 3600))
        local minutes=$(( (age_seconds % 3600) / 60 ))
        echo "${hours}h${minutes}m"
    else
        local days=$((age_seconds / 86400))
        local hours=$(( (age_seconds % 86400) / 3600 ))
        echo "${days}d${hours}h"
    fi
}

# =============================================================================
# Summary Output
# =============================================================================

# Print the validation/verification summary
# Usage: print_summary "preflight" | print_summary "postflight"
print_summary() {
    local mode="${1:-preflight}"
    
    echo ""
    if [[ "$mode" == "preflight" ]]; then
        echo "╔════════════════════════════════════════════════════════════╗"
        echo "║   Validation Summary                                       ║"
        echo "╚════════════════════════════════════════════════════════════╝"
    else
        echo "╔════════════════════════════════════════════════════════════╗"
        echo "║   Verification Summary                                     ║"
        echo "╚════════════════════════════════════════════════════════════╝"
    fi
    
    echo ""
    echo -e "Total Checks:    $TOTAL_CHECKS"
    echo -e "${GREEN}Passed:          $PASSED_CHECKS${NC}"
    echo -e "${RED}Failed:          $FAILED_CHECKS${NC}"
    echo -e "${YELLOW}Warnings:        $WARNING_CHECKS${NC}"
    echo ""

    # Print failed checks if any
    if [[ $FAILED_CHECKS -gt 0 ]]; then
        echo -e "${RED}Failed Checks:${NC}"
        for msg in "${FAILED_MESSAGES[@]}"; do
            echo -e "${RED}  - $msg${NC}"
        done
        echo ""
    fi

    # Print warnings if any
    if [[ $WARNING_CHECKS -gt 0 ]]; then
        echo -e "${YELLOW}Warnings:${NC}"
        for msg in "${WARNING_MESSAGES[@]}"; do
            echo -e "${YELLOW}  - $msg${NC}"
        done
        echo ""
    fi

    # Final result
    if [[ $FAILED_CHECKS -eq 0 ]]; then
        echo -e "${GREEN}━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━${NC}"
        if [[ "$mode" == "preflight" ]]; then
            echo -e "${GREEN}✓ ALL CRITICAL CHECKS PASSED${NC}"
        else
            echo -e "${GREEN}✓ SWITCHOVER VERIFICATION PASSED${NC}"
        fi
        echo -e "${GREEN}━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━${NC}"
        echo ""
        
        if [[ "$mode" == "preflight" ]]; then
            echo "You are ready to proceed with the switchover."
        else
            echo "The ACM switchover appears to have completed successfully."
        fi
        echo ""
        
        if [[ $WARNING_CHECKS -gt 0 ]]; then
            if [[ "$mode" == "preflight" ]]; then
                echo -e "${YELLOW}Note: $WARNING_CHECKS warning(s) detected. Review them before proceeding.${NC}"
            else
                echo -e "${YELLOW}Note: $WARNING_CHECKS warning(s) detected. Review them above.${NC}"
                echo -e "${YELLOW}Some items may need time to stabilize (e.g., metrics collection).${NC}"
            fi
            echo ""
        fi
        
        if [[ "$mode" == "postflight" ]]; then
            echo "Recommended next steps:"
            echo "  1. Verify Grafana dashboards show recent metrics (wait 5-10 minutes)"
            echo "  2. Test cluster management operations (create/update policies, etc.)"
            echo "  3. Monitor for 24 hours before decommissioning old hub"
            echo "  4. Inform stakeholders that switchover is complete"
            echo ""
        fi
        
        return 0
    else
        echo -e "${RED}━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━${NC}"
        if [[ "$mode" == "preflight" ]]; then
            echo -e "${RED}✗ VALIDATION FAILED${NC}"
        else
            echo -e "${RED}✗ VERIFICATION FAILED${NC}"
        fi
        echo -e "${RED}━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━${NC}"
        echo ""
        
        if [[ "$mode" == "preflight" ]]; then
            echo "Please fix the failed checks before proceeding with switchover."
        else
            echo "Critical issues detected. Review the failed checks above."
            echo ""
            echo "Common issues and solutions:"
            echo "  - Clusters not Available: Wait 5-10 minutes for reconnection"
            echo "  - Restore not Finished: Check restore status with 'oc describe restore'"
            echo "  - Observability pods failing: Verify observatorium-api was restarted"
            echo "  - BackupSchedule paused: Unpause with 'oc patch backupschedule ...'"
            echo ""
            echo "If issues persist, consider rollback procedure in the runbook."
        fi
        echo ""

        return 1
    fi
}

# =============================================================================
# GitOps Detection Helpers
# =============================================================================

# Indexed arrays for collecting GitOps-managed resources
# Format: GITOPS_DETECTED_RESOURCES[index]="[context] namespace/Kind/name"
#         GITOPS_DETECTED_MARKERS[index]="marker1,marker2,..."
GITOPS_DETECTED_RESOURCES=()
GITOPS_DETECTED_MARKERS=()
GITOPS_DETECTION_ENABLED=1  # 1=enabled, 0=disabled
GITOPS_MAX_DISPLAY_PER_KIND=10
ARGOCD_ACM_APP_COUNT=0

# Disable GitOps detection (used with --skip-gitops-check)
# Usage: disable_gitops_detection
disable_gitops_detection() {
    GITOPS_DETECTION_ENABLED=0
}

# Check if a resource has GitOps markers (ArgoCD, Flux)
# Usage: detect_gitops_markers "$RESOURCE_JSON"
# Returns: comma-separated list of markers, or empty string if none
# Example: detect_gitops_markers "$(oc get backupschedule foo -o json)"
detect_gitops_markers() {
    local resource_json="$1"
    local markers=""

    if [[ -z "$resource_json" ]]; then
        echo ""
        return 0
    fi

    # Extract labels and annotations
    local labels annotations
    labels=$(echo "$resource_json" | jq -r '.metadata.labels // {} | to_entries | .[] | "\(.key)=\(.value)"' 2>/dev/null || echo "")
    annotations=$(echo "$resource_json" | jq -r '.metadata.annotations // {} | to_entries | .[] | "\(.key)=\(.value)"' 2>/dev/null || echo "")

    # Check labels for GitOps markers
    while IFS= read -r label; do
        [[ -z "$label" ]] && continue
        local key="${label%%=*}"
        local value="${label#*=}"

        # Argo CD instance tracking keys (explicit match)
        if [[ "$key" == "app.kubernetes.io/instance" ]]; then
            [[ -n "$markers" ]] && markers+=","
            markers+="label:${key} (UNRELIABLE)"
            continue
        fi
        if [[ "$key" == "argocd.argoproj.io/instance" ]]; then
            [[ -n "$markers" ]] && markers+=","
            markers+="label:${key}"
            continue
        fi

        # managed-by detection (exact value match to avoid substring false positives)
        if [[ "$key" == "app.kubernetes.io/managed-by" ]]; then
            local value_lower
            value_lower=$(echo "$value" | tr '[:upper:]' '[:lower:]')
            if [[ "$value_lower" == "argocd" ]] || [[ "$value_lower" == "flux" ]] || [[ "$value_lower" == "fluxcd" ]]; then
                [[ -n "$markers" ]] && markers+=","
                markers+="label:app.kubernetes.io/managed-by"
            fi
        else
            local key_lower
            local key_prefix=""
            key_lower=$(echo "$key" | tr '[:upper:]' '[:lower:]')
            if [[ "$key_lower" == */* ]]; then
                key_prefix="${key_lower%%/*}"
            fi

            # Match exact GitOps API groups to avoid false positives from unrelated domains like rollouts.argoproj.io.
            if [[ "$key_prefix" == "argocd.argoproj.io" ]]; then
                [[ -n "$markers" ]] && markers+=","
                markers+="label:${key}"
            # Flux detection
            elif [[ "$key_prefix" == "fluxcd.io" ]] || [[ "$key_prefix" == *.fluxcd.io ]]; then
                [[ -n "$markers" ]] && markers+=","
                markers+="label:${key}"
            fi
        fi
    done <<< "$labels"

    # Check annotations for GitOps markers
    while IFS= read -r annotation; do
        [[ -z "$annotation" ]] && continue
        local key="${annotation%%=*}"

        # Argo CD instance tracking key (explicit match)
        if [[ "$key" == "app.kubernetes.io/instance" ]]; then
            [[ -n "$markers" ]] && markers+=","
            markers+="annotation:${key} (UNRELIABLE)"
            continue
        fi
        if [[ "$key" == "argocd.argoproj.io/instance" ]]; then
            [[ -n "$markers" ]] && markers+=","
            markers+="annotation:${key}"
            continue
        fi

        local key_lower
        local key_prefix=""
        key_lower=$(echo "$key" | tr '[:upper:]' '[:lower:]')
        if [[ "$key_lower" == */* ]]; then
            key_prefix="${key_lower%%/*}"
        fi

        # Match exact GitOps API groups to avoid false positives from unrelated domains like rollouts.argoproj.io.
        if [[ "$key_prefix" == "argocd.argoproj.io" ]]; then
            [[ -n "$markers" ]] && markers+=","
            markers+="annotation:${key}"
        # Flux detection
        elif [[ "$key_prefix" == "fluxcd.io" ]] || [[ "$key_prefix" == *.fluxcd.io ]]; then
            [[ -n "$markers" ]] && markers+=","
            markers+="annotation:${key}"
        fi
    done <<< "$annotations"

    # Deduplicate and return comma-separated (deterministic order)
    if [[ -n "$markers" ]]; then
        echo "$markers" | tr ',' '\n' | sort -u | paste -sd ',' -
    fi
}

# Collect a GitOps-managed resource for later reporting
# Usage: collect_gitops_markers "context" "namespace" "Kind" "name" "markers"
# Example: collect_gitops_markers "primary" "open-cluster-management-backup" "BackupSchedule" "acm-backup" "label:managed-by"
collect_gitops_markers() {
    local context="$1"
    local namespace="$2"
    local kind="$3"
    local name="$4"
    local markers="$5"

    # Skip if detection is disabled or no markers
    if [[ $GITOPS_DETECTION_ENABLED -eq 0 ]] || [[ -z "$markers" ]]; then
        return 0
    fi

    # Build resource identifier
    local resource_id
    if [[ -n "$namespace" ]]; then
        resource_id="[${context}] ${namespace}/${kind}/${name}"
    else
        resource_id="[${context}] ${kind}/${name}"
    fi

    # Add to arrays
    GITOPS_DETECTED_RESOURCES+=("$resource_id")
    GITOPS_DETECTED_MARKERS+=("$markers")
}

# Print consolidated GitOps detection report
# Usage: print_gitops_report
print_gitops_report() {
    # Skip if detection is disabled
    if [[ $GITOPS_DETECTION_ENABLED -eq 0 ]]; then
        return 0
    fi

    local count=${#GITOPS_DETECTED_RESOURCES[@]}

    # Skip if no detections
    if [[ $count -eq 0 ]]; then
        return 0
    fi

    echo ""
    echo -e "${YELLOW}━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━${NC}"
    if [[ $count -eq 1 ]]; then
        echo -e "${YELLOW}GitOps-related markers detected ($count warning)${NC}"
    else
        echo -e "${YELLOW}GitOps-related markers detected ($count warnings)${NC}"
    fi
    echo -e "${YELLOW}━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━${NC}"
    echo -e "${YELLOW}Coordinate changes with GitOps to avoid drift after switchover.${NC}"
    echo ""
    ((WARNING_CHECKS+=count)) || true
    ((TOTAL_CHECKS+=count)) || true
    if [[ $count -eq 1 ]]; then
        WARNING_MESSAGES+=("GitOps-related marker detected on 1 resource; coordinate changes with GitOps to avoid drift after switchover.")
    else
        WARNING_MESSAGES+=("GitOps-related markers detected on $count resources; coordinate changes with GitOps to avoid drift after switchover.")
    fi

    # Sort resources for consistent output (matches Python implementation)
    # Format: index:resource:markers, then sort by resource identifier
    local -a sorted_entries
    for i in "${!GITOPS_DETECTED_RESOURCES[@]}"; do
        sorted_entries+=("$i|${GITOPS_DETECTED_RESOURCES[$i]}|${GITOPS_DETECTED_MARKERS[$i]}")
    done

    # Sort by resource identifier (field 2), then rebuild arrays
    local -a sorted_resources
    local -a sorted_markers
    local -a sorted_indices

    while IFS='|' read -r idx resource markers; do
        sorted_indices+=("$idx")
        sorted_resources+=("$resource")
        sorted_markers+=("$markers")
    done < <(printf '%s\n' "${sorted_entries[@]}" | sort -t'|' -k2)

    # Replace original arrays with sorted versions
    GITOPS_DETECTED_RESOURCES=("${sorted_resources[@]}")
    GITOPS_DETECTED_MARKERS=("${sorted_markers[@]}")

    # Group by kind for summarization
    declare -A kind_counts
    declare -A kind_displayed
    local i

    # Count resources by kind (arrays are now sorted)
    for i in "${!GITOPS_DETECTED_RESOURCES[@]}"; do
        local resource="${GITOPS_DETECTED_RESOURCES[$i]}"
        # Extract kind from resource identifier
        # Format: "[context] namespace/Kind/name" or "[context] Kind/name"
        local kind
        kind=$(echo "$resource" | sed -E 's/^\[[^]]+\] ([^/]+\/)?([^/]+)\/[^/]+$/\2/')
        # Use default expansion to avoid unbound variable errors under set -u
        if [[ -z "${kind_counts[$kind]:-}" ]]; then
            kind_counts[$kind]=0
            kind_displayed[$kind]=0
        fi
        ((++kind_counts[$kind])) || true
    done

    # Display resources with truncation per kind (arrays are now sorted)
    for i in "${!GITOPS_DETECTED_RESOURCES[@]}"; do
        local resource="${GITOPS_DETECTED_RESOURCES[$i]}"
        local markers="${GITOPS_DETECTED_MARKERS[$i]}"

        # Extract kind
        local kind
        kind=$(echo "$resource" | sed -E 's/^\[[^]]+\] ([^/]+\/)?([^/]+)\/[^/]+$/\2/')

        # Check if we've hit the display limit for this kind
        # Use default expansion to avoid unbound variable errors under set -u
        if [[ ${kind_displayed[$kind]:-0} -ge $GITOPS_MAX_DISPLAY_PER_KIND ]]; then
            # Only show "and X more" message once per kind
            if [[ ${kind_displayed[$kind]:-0} -eq $GITOPS_MAX_DISPLAY_PER_KIND ]]; then
                local remaining=$((${kind_counts[$kind]:-0} - GITOPS_MAX_DISPLAY_PER_KIND))
                echo -e "${YELLOW}  ... and $remaining more ${kind}(s)${NC}"
                # Increment to prevent showing message again
                ((kind_displayed[$kind]++)) || true
            fi
            continue
        fi

        echo -e "${YELLOW}${resource}${NC}"
        # Print each marker
        IFS=',' read -ra marker_array <<< "$markers"
        for marker in "${marker_array[@]}"; do
            echo -e "${YELLOW}  → ${marker}${NC}"
        done

        ((kind_displayed[$kind]++)) || true
    done

    echo ""
}

# Print advisory warning when ACM-touching ArgoCD Applications are found
# but --argocd-manage was not used. Non-blocking.
print_argocd_advisory_warning() {
    if [[ ${ARGOCD_ACM_APP_COUNT:-0} -gt 0 ]]; then
        echo ""
        echo -e "${YELLOW}⚠ Argo CD Applications managing ACM resources detected.${NC}"
        echo -e "${YELLOW}  Consider using --argocd-manage (Python tool) to pause auto-sync during switchover.${NC}"
        echo -e "${YELLOW}  Without pausing, Argo CD may revert switchover changes.${NC}"
        echo -e "${YELLOW}  To suppress this warning: --skip-gitops-check${NC}"
        echo ""
        ((WARNING_CHECKS+=1)) || true
        ((TOTAL_CHECKS+=1)) || true
        WARNING_MESSAGES+=("Argo CD Applications managing ACM resources detected; consider using --argocd-manage to pause auto-sync.")
    fi
}

# Returns 0 if applications.argoproj.io CRD exists, 1 if not found,
# 2 if unable to determine (auth/API error).
probe_argocd_crd() {
    local context="$1"
    local crd_stderr
    local crd_rc=0
    crd_stderr=$("$CLUSTER_CLI_BIN" --context="$context" get crd applications.argoproj.io 2>&1 >/dev/null) || crd_rc=$?
    if [[ $crd_rc -ne 0 ]]; then
        if echo "$crd_stderr" | grep -qiE '(NotFound|not found|no matches|the server doesn.t have a resource)'; then
            return 1
        fi
        return 2
    fi
    return 0
}

# Check ArgoCD instances and ACM-related resources managed by ArgoCD Applications.
# Supports both operator install (argocds.argoproj.io) and vanilla Argo CD (applications.argoproj.io only).
# Usage: check_argocd_acm_resources "context" "label"
check_argocd_acm_resources() {
    local context="$1"
    local label="$2"

    if [[ $GITOPS_DETECTION_ENABLED -eq 0 ]]; then
        return 0
    fi

    # F3 fix: Differentiate CRD-not-found from auth/API failures instead of
    # treating any non-zero exit as "CRD absent".
    local crd_stderr
    local crd_rc=0
    crd_stderr=$("$CLUSTER_CLI_BIN" --context="$context" get crd applications.argoproj.io 2>&1 >/dev/null) || crd_rc=$?
    if [[ $crd_rc -ne 0 ]]; then
        if echo "$crd_stderr" | grep -qiE '(NotFound|not found|no matches|the server doesn.t have a resource)'; then
            check_pass "$label: Argo CD Applications CRD not found (skipping ArgoCD GitOps check)"
            return 0
        elif echo "$crd_stderr" | grep -qiE '(Unauthorized|Forbidden|forbidden|unauthorized)'; then
            check_warn "$label: Unable to check Argo CD CRD (auth/RBAC denied); cannot determine GitOps risk"
            echo -e "${YELLOW}       Error: ${crd_stderr}${NC}"
            return 0
        else
            check_warn "$label: Unable to check Argo CD CRD (API error); cannot determine GitOps risk"
            echo -e "${YELLOW}       Error: ${crd_stderr}${NC}"
            return 0
        fi
    fi

    local ns_regex='^(open-cluster-management($|-.*)|open-cluster-management-backup$|open-cluster-management-observability$|open-cluster-management-global-set$|multicluster-engine$|local-cluster)$'
    local kinds_json='["MultiClusterHub","MultiClusterEngine","MultiClusterObservability","ManagedCluster","ManagedClusterSet","ManagedClusterSetBinding","Placement","PlacementBinding","Policy","PolicySet","BackupSchedule","Restore","DataProtectionApplication","ClusterDeployment"]'

    local found_any=0
    local has_argocds_crd=0
    local argocd_count=0

    # Operator install: argocds.argoproj.io exists -> list instances (informational)
    if "$CLUSTER_CLI_BIN" --context="$context" get crd argocds.argoproj.io &>/dev/null; then
        has_argocds_crd=1
        local argocd_json
        local argocd_list_stderr_file
        argocd_list_stderr_file=$(mktemp)
        local argocd_list_rc=0
        argocd_json=$("$CLUSTER_CLI_BIN" --context="$context" get argocds.argoproj.io -A -o json 2>"$argocd_list_stderr_file") || argocd_list_rc=$?
        if [[ $argocd_list_rc -ne 0 ]]; then
            check_warn "$label: Unable to list ArgoCD instances (API error); continuing without instance details"
            echo -e "${YELLOW}       Error: $(cat "$argocd_list_stderr_file")${NC}"
            argocd_json='{"items":[]}'
        fi
        rm -f "$argocd_list_stderr_file"
        argocd_count=$(echo "$argocd_json" | jq '.items | length' 2>/dev/null || echo 0)

        if [[ $argocd_count -gt 0 ]]; then
            echo ""
            echo -e "${BLUE}ArgoCD instances on ${label}:${NC}"
            echo "$argocd_json" | jq -r '.items[] | "  - \(.metadata.namespace)/\(.metadata.name)"'
            echo ""
        fi
    fi

    # F2 fix: Always scan Applications cluster-wide regardless of install type.
    # Operator-based Argo CD can watch namespaces other than its own control-plane
    # namespace, so per-instance-namespace scans miss watched-namespace Applications.
    local all_apps_json
    local apps_list_stderr_file
    apps_list_stderr_file=$(mktemp)
    local apps_list_rc=0
    all_apps_json=$("$CLUSTER_CLI_BIN" --context="$context" get applications.argoproj.io -A -o json 2>"$apps_list_stderr_file") || apps_list_rc=$?
    if [[ $apps_list_rc -ne 0 ]]; then
        check_warn "$label: Unable to list Argo CD Applications (API error); cannot determine GitOps risk"
        echo -e "${YELLOW}       Error: $(cat "$apps_list_stderr_file")${NC}"
        rm -f "$apps_list_stderr_file"
        return 0
    fi
    rm -f "$apps_list_stderr_file"
    local app_count
    app_count=$(echo "$all_apps_json" | jq '.items | length' 2>/dev/null || echo 0)

    if [[ $app_count -eq 0 ]]; then
        check_pass "$label: No Argo CD Applications found"
        return 0
    fi

    echo ""
    echo -e "${BLUE}Argo CD on ${label}:${NC}"
    if [[ $has_argocds_crd -eq 0 ]]; then
        echo -e "  (Vanilla install: applications.argoproj.io only, no argocds.argoproj.io)"
    elif [[ $argocd_count -gt 0 ]]; then
        echo -e "  (Operator install: $argocd_count instance(s); scanning all Applications cluster-wide)"
    else
        echo -e "  (No ArgoCD instances detected; scanning Applications cluster-wide)"
    fi
    echo ""

    local app_output
    app_output=$(echo "$all_apps_json" | jq -r --arg ns_regex "$ns_regex" --argjson kinds "$kinds_json" '
            def fmt($r):
                ($r.namespace // "-") as $ns
                | if $ns == "-" then
                        "    - \($r.kind) \($r.name)"
                    else
                        "    - \($r.kind) \($ns)/\($r.name)"
                    end;
            (.items // [])
            | map(select(type=="object"))
            | .[]
            | . as $app
            | ($app.status.resources // [])
            | if type=="array" then . else [] end
            | map(select(type=="object") | select(has("kind")))
            | map(select(((.namespace // "") | test($ns_regex)) or (.kind as $k | ($kinds | index($k)))))
            | sort_by(.kind,.namespace,.name)
            | if length>0 then
                    ("\n  Application: \($app.metadata.namespace)/\($app.metadata.name) (\(length) resources)"),
                    (.[0:5] | map(fmt(.))[]),
                    (if length > 5 then "    - ... and \(length - 5) more" else empty end)
                else empty end
    ')
    if [[ -n "$app_output" ]]; then
        found_any=1
        local acm_app_count
        acm_app_count=$(echo "$app_output" | grep -c '^\s*Application:' || true)
        ((ARGOCD_ACM_APP_COUNT+=acm_app_count)) || true
        echo -e "${YELLOW}ACM resources managed by Argo CD Applications:${NC}"
        echo "$app_output"
    fi

    if [[ $found_any -eq 1 ]]; then
        check_warn "$label: ACM resources detected in ArgoCD Applications"
        echo -e "${YELLOW}       GitOps reconciliation may override switchover changes and cause drift.${NC}"
        echo -e "${YELLOW}       Pause/scope ArgoCD apps for ACM resources before switchover.${NC}"
    else
        check_pass "$label: No ACM resources detected in ArgoCD Applications"
    fi
}
