#!/bin/bash
#
# ACM Switchover RBAC Bootstrap Script
#
# This script automates the complete RBAC setup for the ACM switchover tool:
#   1. Deploys RBAC manifests (namespace, service accounts, roles, bindings)
#   2. Generates SA kubeconfigs with unique user names
#   3. Validates permissions using check_rbac.py
#
# Usage:
#   ./setup-rbac.sh --admin-kubeconfig <path> --context <context> [OPTIONS]
#
# Required:
#   --admin-kubeconfig <path>  - Path to kubeconfig with cluster-admin privileges
#   --context <context>        - Kubernetes context to deploy RBAC to
#
# Options:
#   --role <role>              - Role to deploy: operator, validator, both (default: both)
#   --include-decommission     - Also deploy/validate optional decommission RBAC for operator teardown
#   --include-import-secret-read - Also deploy/validate optional import Secret read RBAC (new hub,
#                                  klusterlet verification with managed-cluster contexts)
#   --token-duration <dur>     - Token validity duration (default: ${DEFAULT_TOKEN_DURATION})
#   --output-dir <dir>         - Output directory for kubeconfigs (default: ./kubeconfigs)
#   --skip-kubeconfig          - Skip kubeconfig generation
#   --skip-validation          - Skip RBAC validation after deployment
#   --dry-run                  - Show what would be deployed without making changes
#   -h, --help                 - Show this help message
#
# Examples:
#   # Full setup for operator role on a single hub
#   ./setup-rbac.sh --admin-kubeconfig ~/.kube/admin.yaml --context prod-hub --role operator
#
#   # Setup for both roles with custom token duration
#   ./setup-rbac.sh --admin-kubeconfig ~/.kube/admin.yaml --context prod-hub --token-duration 72h
#
#   # Dry-run to preview changes
#   ./setup-rbac.sh --admin-kubeconfig ~/.kube/admin.yaml --context prod-hub --dry-run
#

set -euo pipefail

# Determine script directory
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "$SCRIPT_DIR/.." && pwd)"

# Source shared libraries
source "${SCRIPT_DIR}/constants.sh"
source "${SCRIPT_DIR}/lib-common.sh"

echo "WARNING: setup-rbac.sh is deprecated. Use 'ansible-playbook playbooks/rbac_bootstrap.yml' instead." >&2

# =============================================================================
# Configuration
# =============================================================================
# RBAC constants (SWITCHOVER_NAMESPACE, OPERATOR_SA, VALIDATOR_SA) are sourced from constants.sh
RBAC_MANIFEST_DIR="${REPO_ROOT}/deploy/rbac"

# =============================================================================
# Default values
# =============================================================================
ADMIN_KUBECONFIG=""
CONTEXT=""
ROLE="both"
TOKEN_DURATION="${DEFAULT_TOKEN_DURATION}"
OUTPUT_DIR="./kubeconfigs"
INCLUDE_DECOMMISSION=false
INCLUDE_IMPORT_SECRET_READ=false
SKIP_KUBECONFIG=false
SKIP_VALIDATION=false
DRY_RUN=false

# =============================================================================
# Parse arguments
# =============================================================================
while [[ $# -gt 0 ]]; do
    case "$1" in
        --admin-kubeconfig)
            if [[ -n "${2:-}" && "${2:0:1}" != "-" ]]; then
                ADMIN_KUBECONFIG="$2"
                shift 2
            else
                echo "Error: --admin-kubeconfig requires a path value" >&2
                exit 1
            fi
            ;;
        --context)
            if [[ -n "${2:-}" && "${2:0:1}" != "-" ]]; then
                CONTEXT="$2"
                shift 2
            else
                echo "Error: --context requires a value" >&2
                exit 1
            fi
            ;;
        --role)
            if [[ -n "${2:-}" && "${2:0:1}" != "-" ]]; then
                ROLE="$2"
                if [[ ! "$ROLE" =~ ^(operator|validator|both)$ ]]; then
                    echo "Error: --role must be one of: operator, validator, both" >&2
                    exit 1
                fi
                shift 2
            else
                echo "Error: --role requires a value (operator, validator, both)" >&2
                exit 1
            fi
            ;;
        --token-duration)
            if [[ -n "${2:-}" && "${2:0:1}" != "-" ]]; then
                TOKEN_DURATION="$2"
                shift 2
            else
                echo "Error: --token-duration requires a value (e.g., ${DEFAULT_TOKEN_DURATION})" >&2
                exit 1
            fi
            ;;
        --include-decommission)
            INCLUDE_DECOMMISSION=true
            shift
            ;;
        --include-import-secret-read)
            INCLUDE_IMPORT_SECRET_READ=true
            shift
            ;;
        --output-dir)
            if [[ -n "${2:-}" && "${2:0:1}" != "-" ]]; then
                OUTPUT_DIR="$2"
                shift 2
            else
                echo "Error: --output-dir requires a path value" >&2
                exit 1
            fi
            ;;
        --skip-kubeconfig)
            SKIP_KUBECONFIG=true
            shift
            ;;
        --skip-validation)
            SKIP_VALIDATION=true
            shift
            ;;
        --dry-run)
            DRY_RUN=true
            shift
            ;;
        --help|-h)
            echo "ACM Switchover RBAC Bootstrap Script"
            echo ""
            echo "Usage: $0 --admin-kubeconfig <path> --context <context> [OPTIONS]"
            echo ""
            echo "Required:"
            echo "  --admin-kubeconfig <path>  Path to kubeconfig with cluster-admin privileges"
            echo "  --context <context>        Kubernetes context to deploy RBAC to"
            echo ""
            echo "Options:"
            echo "  --role <role>              Role to deploy: operator, validator, both (default: both)"
            echo "  --include-decommission     Also deploy/validate optional decommission RBAC"
            echo "  --include-import-secret-read"
            echo "                             Also deploy/validate optional import Secret read RBAC"
            echo "  --token-duration <dur>     Token validity duration (default: ${DEFAULT_TOKEN_DURATION})"
            echo "  --output-dir <dir>         Output directory for kubeconfigs (default: ./kubeconfigs)"
            echo "  --skip-kubeconfig          Skip kubeconfig generation"
            echo "  --skip-validation          Skip RBAC validation after deployment"
            echo "  --dry-run                  Show what would be deployed without making changes"
            echo "  -h, --help                 Show this help message"
            echo ""
            echo "Examples:"
            echo "  $0 --admin-kubeconfig ~/.kube/admin.yaml --context prod-hub --role operator"
            echo "  $0 --admin-kubeconfig ~/.kube/admin.yaml --context prod-hub --role operator --include-decommission"
            echo "  $0 --admin-kubeconfig ~/.kube/admin.yaml --context prod-hub --token-duration 72h"
            echo "  $0 --admin-kubeconfig ~/.kube/admin.yaml --context prod-hub --dry-run"
            exit 0
            ;;
        *)
            echo "Unknown option: $1" >&2
            echo "Use --help for usage information" >&2
            exit 1
            ;;
    esac
done

# =============================================================================
# Validate required arguments
# =============================================================================
if [[ -z "$ADMIN_KUBECONFIG" ]]; then
    echo "Error: --admin-kubeconfig is required" >&2
    echo "" >&2
    echo "For safety, this script requires an explicit admin kubeconfig path." >&2
    echo "This ensures you're aware of which credentials are being used for" >&2
    echo "privileged operations and provides an audit trail." >&2
    echo "" >&2
    echo "Usage: $0 --admin-kubeconfig <path> --context <context> [OPTIONS]" >&2
    exit 1
fi

if [[ -z "$CONTEXT" ]]; then
    echo "Error: --context is required" >&2
    echo "" >&2
    echo "Usage: $0 --admin-kubeconfig <path> --context <context> [OPTIONS]" >&2
    exit 1
fi

if [[ ! -f "$ADMIN_KUBECONFIG" ]]; then
    echo "Error: Admin kubeconfig file not found: $ADMIN_KUBECONFIG" >&2
    exit 1
fi

if [[ ! -d "$RBAC_MANIFEST_DIR" ]]; then
    echo "Error: RBAC manifests directory not found: $RBAC_MANIFEST_DIR" >&2
    echo "Are you running this script from the repository root?" >&2
    exit 1
fi

# F4 fix: Sanitize context name for filesystem-safe filenames.
# Contexts like 'admin/api-ci-aws' or 'default/api.example.com:6443/admin'
# contain characters that break filename interpolation.
# A short sha256 fingerprint is appended so distinct contexts that sanitize to the
# same string (e.g. 'admin/api-ci-aws' vs 'admin:api-ci-aws') produce unique names.
sanitize_context() {
    local clean
    clean=$(echo "$1" | sed 's/[^A-Za-z0-9._-]/_/g')
    local hash
    if command -v sha256sum &>/dev/null; then
        hash=$(printf '%s' "$1" | sha256sum | cut -c1-8)
    elif command -v shasum &>/dev/null; then
        hash=$(printf '%s' "$1" | shasum -a 256 | cut -c1-8)
    else
        echo "Error: Neither sha256sum nor shasum found. Cannot sanitize context names." >&2
        exit 1
    fi
    echo "${clean}_${hash}"
}
SANITIZED_CONTEXT=$(sanitize_context "$CONTEXT")

if $INCLUDE_DECOMMISSION && [[ "$ROLE" == "validator" ]]; then
    echo "Error: --include-decommission requires --role operator or --role both" >&2
    exit 1
fi

if $INCLUDE_IMPORT_SECRET_READ && [[ "$ROLE" == "validator" ]]; then
    echo "Error: --include-import-secret-read requires --role operator or --role both" >&2
    exit 1
fi

# =============================================================================
# Setup kubectl with admin credentials
# =============================================================================
KUBECTL_ARGS=(--kubeconfig="$ADMIN_KUBECONFIG" --context="$CONTEXT")

# Validate connection
echo ""
print_version_banner "ACM Switchover RBAC Setup"
echo ""

if $DRY_RUN; then
    echo -e "${YELLOW}DRY-RUN MODE: No changes will be made${NC}"
    echo ""
fi

echo "Validating cluster connection..."
if ! kubectl "${KUBECTL_ARGS[@]}" cluster-info &>/dev/null; then
    echo "Error: Cannot connect to cluster using context '$CONTEXT'" >&2
    echo "Please verify:" >&2
    echo "  - The kubeconfig path is correct: $ADMIN_KUBECONFIG" >&2
    echo "  - The context exists: $CONTEXT" >&2
    echo "  - You have cluster-admin privileges" >&2
    exit 1
fi

check_pass "Connected to cluster via context: $CONTEXT"

# Verify admin privileges by checking if we can access cluster-level resources
if ! kubectl "${KUBECTL_ARGS[@]}" auth can-i create namespace --all-namespaces &>/dev/null; then
    check_fail "Insufficient privileges: cluster-admin access required"
    echo "" >&2
    echo "This script needs cluster-admin privileges to:" >&2
    echo "  - Create the '$SWITCHOVER_NAMESPACE' namespace" >&2
    echo "  - Create ServiceAccounts" >&2
    echo "  - Create ClusterRoles and ClusterRoleBindings" >&2
    echo "  - Create Roles and RoleBindings in ACM namespaces" >&2
    exit 1
fi
check_pass "Verified cluster-admin privileges"

# --ignore-not-found suppresses only NotFound. A failed read must stop before any apply.
if ! namespace_result=$(kubectl "${KUBECTL_ARGS[@]}" get namespace "$OBSERVABILITY_NAMESPACE" \
    --ignore-not-found=true -o name); then
    check_fail "Cannot determine whether $OBSERVABILITY_NAMESPACE exists"
    exit 1
fi

observability_namespace_to_skip=""
if [[ -z "$namespace_result" ]]; then
    observability_namespace_to_skip="$OBSERVABILITY_NAMESPACE"
    echo "Skipping Observability Roles and RoleBindings because $OBSERVABILITY_NAMESPACE is absent."
fi

# Filtering is needed for either a specific role or an absent Observability namespace.
yaml_filter=""
if [[ "$ROLE" != "both" || -n "$observability_namespace_to_skip" ]]; then
    if command -v yq &>/dev/null; then
        yaml_filter=yq
    else
        for candidate in python3 python3.12; do
            if command -v "$candidate" &>/dev/null &&
                "$candidate" -c 'import sys; sys.path[:] = [p for p in sys.path if p != ""]; import yaml' &>/dev/null; then
                yaml_filter="$candidate"
                break
            fi
        done
    fi
    if [[ -z "$yaml_filter" ]]; then
        check_fail "yq (or python3 with PyYAML) is required to filter RBAC manifests"
        echo "  Install yq: https://github.com/mikefarah/yq#install" >&2
        exit 1
    fi
fi

# =============================================================================
# Deploy RBAC manifests
# =============================================================================
section_header "Deploying RBAC Resources"

# Function to apply manifest with dry-run support
apply_manifest() {
    local manifest="$1"
    local description="$2"
    
    if [[ ! -f "$manifest" ]]; then
        check_warn "Manifest not found: $manifest"
        return 1
    fi
    
    if $DRY_RUN; then
        echo "  Would apply: $manifest"
        # Validate the manifest is valid YAML
        if kubectl "${KUBECTL_ARGS[@]}" apply --dry-run=client -f "$manifest" >/dev/null; then
            check_pass "[dry-run] $description"
        else
            check_fail "[dry-run] $description - invalid manifest"
            return 1
        fi
    else
        if kubectl "${KUBECTL_ARGS[@]}" apply -f "$manifest" >/dev/null; then
            check_pass "$description"
        else
            check_fail "$description"
            return 1
        fi
    fi
    return 0
}

# Filter and apply a manifest for the selected role and, when needed, omit a namespace.
apply_role_filtered() {
    local manifest="$1"
    local description="$2"
    local target_role="$3"  # operator, validator, or both
    local excluded_namespace="${4:-}"
    
    if [[ ! -f "$manifest" ]]; then
        check_warn "Manifest not found: $manifest"
        return 1
    fi
    
    if [[ "$target_role" == "both" && -z "$excluded_namespace" ]]; then
        # Apply everything
        apply_manifest "$manifest" "$description"
        return $?
    fi
    
    # Create temporary file for filtered manifest
    local temp_manifest
    temp_manifest=$(mktemp)
    trap 'rm -f "$temp_manifest"' RETURN

    if [[ "$yaml_filter" == "yq" ]]; then
        local selector="true"
        if [[ "$target_role" != "both" ]]; then
            selector=".metadata.labels.\"app.kubernetes.io/role\" == \"$target_role\""
        fi
        if [[ -n "$excluded_namespace" ]]; then
            selector+=" and .metadata.namespace != \"$excluded_namespace\""
        fi
        if ! yq "select($selector)" "$manifest" > "$temp_manifest"; then
            check_fail "Failed to filter $description"
            return 1
        fi
    else
        if ! "$yaml_filter" - "$manifest" "$target_role" "$excluded_namespace" "$temp_manifest" <<'PY'
import sys

sys.path[:] = [p for p in sys.path if p != ""]
import yaml

manifest_path, target_role, excluded_namespace, out_path = sys.argv[1:5]
with open(manifest_path, "r", encoding="utf-8") as src:
    docs = [
        doc
        for doc in yaml.safe_load_all(src)
        if isinstance(doc, dict)
        and isinstance(doc.get("metadata"), dict)
        and (not excluded_namespace or doc["metadata"].get("namespace") != excluded_namespace)
        and (
            target_role == "both"
            or (
                isinstance(doc["metadata"].get("labels"), dict)
                and doc["metadata"]["labels"].get("app.kubernetes.io/role") == target_role
            )
        )
    ]

with open(out_path, "w", encoding="utf-8") as dst:
    if docs:
        yaml.safe_dump_all(docs, dst, sort_keys=False)
PY
        then
            check_fail "Failed to filter $description"
            return 1
        fi
    fi
    
    # Check if any documents matched
    if [[ ! -s "$temp_manifest" ]]; then
        check_warn "No resources found for role '$target_role' in $manifest"
        return 0
    fi
    
    # Apply the filtered manifest
    if $DRY_RUN; then
        echo "  Would apply (filtered for $target_role): $manifest"
        # Validate the filtered manifest is valid YAML
        if kubectl "${KUBECTL_ARGS[@]}" apply --dry-run=client -f "$temp_manifest" >/dev/null; then
            check_pass "[dry-run] $description (role: $target_role)"
        else
            check_fail "[dry-run] $description (role: $target_role) - invalid manifest"
            return 1
        fi
    else
        if kubectl "${KUBECTL_ARGS[@]}" apply -f "$temp_manifest" >/dev/null; then
            check_pass "$description (role: $target_role)"
        else
            check_fail "$description (role: $target_role)"
            return 1
        fi
    fi
    return 0
}

echo ""
echo "Deploying to context: $CONTEXT"
echo "Role configuration: $ROLE"
echo "Include decommission RBAC: $INCLUDE_DECOMMISSION"
echo "Include import Secret read RBAC: $INCLUDE_IMPORT_SECRET_READ"
echo ""

# Step 1: Create namespace
apply_manifest "${RBAC_MANIFEST_DIR}/namespace.yaml" "Namespace: $SWITCHOVER_NAMESPACE"

# Step 2: Create ServiceAccounts
apply_role_filtered "${RBAC_MANIFEST_DIR}/serviceaccount.yaml" "ServiceAccounts" "$ROLE"

# Step 3: Create ClusterRoles
apply_role_filtered "${RBAC_MANIFEST_DIR}/clusterrole.yaml" "ClusterRoles" "$ROLE"

# Step 4: Create ClusterRoleBindings
apply_role_filtered "${RBAC_MANIFEST_DIR}/clusterrolebinding.yaml" "ClusterRoleBindings" "$ROLE"

if $INCLUDE_DECOMMISSION; then
    echo ""
    echo "Applying optional decommission RBAC extension..."
    apply_manifest "${RBAC_MANIFEST_DIR}/extensions/decommission/clusterrole.yaml" "Decommission ClusterRole"
    apply_manifest \
        "${RBAC_MANIFEST_DIR}/extensions/decommission/clusterrolebinding.yaml" \
        "Decommission ClusterRoleBinding"
fi

if $INCLUDE_IMPORT_SECRET_READ; then
    echo ""
    echo "Applying optional import Secret read RBAC extension..."
    apply_manifest "${RBAC_MANIFEST_DIR}/extensions/import-secret-read/clusterrole.yaml" \
        "Import Secret read ClusterRole"
    apply_manifest "${RBAC_MANIFEST_DIR}/extensions/import-secret-read/clusterrolebinding.yaml" \
        "Import Secret read ClusterRoleBinding"
fi

# Step 5: Create namespace-scoped Roles and RoleBindings
apply_role_filtered "${RBAC_MANIFEST_DIR}/role.yaml" "Namespace-scoped Roles" "$ROLE" "$observability_namespace_to_skip"
apply_role_filtered "${RBAC_MANIFEST_DIR}/rolebinding.yaml" "Namespace-scoped RoleBindings" "$ROLE" "$observability_namespace_to_skip"

# =============================================================================
# Generate kubeconfigs
# =============================================================================
if ! $SKIP_KUBECONFIG; then
    section_header "Generating Kubeconfigs"
    
    # Create output directory
    if $DRY_RUN; then
        echo "Would create directory: $OUTPUT_DIR"
    else
        install -d -m 700 "$OUTPUT_DIR"
    fi
    
    # Generate kubeconfigs based on role selection
    generate_kubeconfig() {
        local sa_name="$1"
        local output_file="$2"
        local user_name="$3"
        local error_file="${output_file}.err"
        
        if $DRY_RUN; then
            echo "Would generate kubeconfig:"
            echo "  Service Account: $sa_name"
            echo "  Output file: $output_file"
            echo "  User name: $user_name"
            echo "  Token duration: $TOKEN_DURATION"
            check_pass "[dry-run] Would generate $output_file"
        else
            # Use the generate-sa-kubeconfig.sh script
            rm -f "$error_file"
            if (
                umask 077
                "${SCRIPT_DIR}/generate-sa-kubeconfig.sh" \
                    --kubeconfig "$ADMIN_KUBECONFIG" \
                    --context "$CONTEXT" \
                    --user "$user_name" \
                    --token-duration "$TOKEN_DURATION" \
                    "$SWITCHOVER_NAMESPACE" "$sa_name" > "$output_file" 2> "$error_file"
            ); then
                rm -f "$error_file"
                chmod 600 "$output_file" || true
                check_pass "Generated kubeconfig: $output_file"
                echo "  User name: $user_name"
                echo "  Token duration: $TOKEN_DURATION"
            else
                if [[ -s "$error_file" ]]; then
                    cat "$error_file" >&2
                fi
                rm -f "$error_file"
                check_fail "Failed to generate kubeconfig for $sa_name"
            fi
        fi
    }
    
    echo ""
    echo "Output directory: $OUTPUT_DIR"
    echo ""
    
    case "$ROLE" in
        operator)
            generate_kubeconfig "$OPERATOR_SA" "${OUTPUT_DIR}/${SANITIZED_CONTEXT}-operator.yaml" "${SANITIZED_CONTEXT}-operator"
            ;;
        validator)
            generate_kubeconfig "$VALIDATOR_SA" "${OUTPUT_DIR}/${SANITIZED_CONTEXT}-validator.yaml" "${SANITIZED_CONTEXT}-validator"
            ;;
        both)
            generate_kubeconfig "$OPERATOR_SA" "${OUTPUT_DIR}/${SANITIZED_CONTEXT}-operator.yaml" "${SANITIZED_CONTEXT}-operator"
            generate_kubeconfig "$VALIDATOR_SA" "${OUTPUT_DIR}/${SANITIZED_CONTEXT}-validator.yaml" "${SANITIZED_CONTEXT}-validator"
            ;;
    esac
fi

# =============================================================================
# Validate RBAC permissions
# =============================================================================
if ! $SKIP_VALIDATION && ! $DRY_RUN && ! $SKIP_KUBECONFIG; then
    section_header "Validating RBAC Permissions"
    
    CHECK_RBAC="${REPO_ROOT}/check_rbac.py"
    
    if [[ ! -f "$CHECK_RBAC" ]]; then
        check_warn "check_rbac.py not found, skipping validation"
    else
        validate_role() {
            local role="$1"
            local kubeconfig_file="$2"
            local include_decommission="$3"
            local include_import_secret_read="${4:-false}"
            local check_args=(--role "$role")
            
            echo ""
            echo "Validating $role role permissions..."

            if [[ "$include_decommission" == "true" ]]; then
                check_args+=(--include-decommission)
            fi
            if [[ "$include_import_secret_read" == "true" ]]; then
                check_args+=(--include-import-secret-read)
            fi
            if [[ -n "$observability_namespace_to_skip" ]]; then
                check_args+=(--skip-observability)
            fi
            
            # Set KUBECONFIG to use the generated kubeconfig
            if KUBECONFIG="$kubeconfig_file" python3 "$CHECK_RBAC" "${check_args[@]}" 2>/dev/null; then
                check_pass "RBAC validation passed for $role role"
            else
                check_fail "RBAC validation failed for $role role"
                echo "  Run manually to see details:"
                echo "  KUBECONFIG=$kubeconfig_file python3 $CHECK_RBAC ${check_args[*]} --verbose"
            fi
        }
        
        case "$ROLE" in
            operator)
                validate_role "operator" "${OUTPUT_DIR}/${SANITIZED_CONTEXT}-operator.yaml" "$INCLUDE_DECOMMISSION" \
                    "$INCLUDE_IMPORT_SECRET_READ"
                ;;
            validator)
                validate_role "validator" "${OUTPUT_DIR}/${SANITIZED_CONTEXT}-validator.yaml" "false"
                ;;
            both)
                validate_role "operator" "${OUTPUT_DIR}/${SANITIZED_CONTEXT}-operator.yaml" "$INCLUDE_DECOMMISSION" \
                    "$INCLUDE_IMPORT_SECRET_READ"
                validate_role "validator" "${OUTPUT_DIR}/${SANITIZED_CONTEXT}-validator.yaml" "false"
                ;;
        esac
    fi
fi

# =============================================================================
# Summary
# =============================================================================
section_header "Summary"

echo ""
if $DRY_RUN; then
    echo -e "${YELLOW}DRY-RUN COMPLETE${NC}"
    echo ""
    echo "To apply these changes, run without --dry-run:"
    echo "  $0 --admin-kubeconfig $ADMIN_KUBECONFIG --context $CONTEXT --role $ROLE"
else
    echo -e "${GREEN}RBAC SETUP COMPLETE${NC}"
    echo ""
    echo "Deployed to context: $CONTEXT"
    echo "Role(s) configured: $ROLE"
    
    if ! $SKIP_KUBECONFIG; then
        echo ""
        echo "Generated kubeconfigs:"
        case "$ROLE" in
            operator)
                echo "  Operator: ${OUTPUT_DIR}/${SANITIZED_CONTEXT}-operator.yaml"
                ;;
            validator)
                echo "  Validator: ${OUTPUT_DIR}/${SANITIZED_CONTEXT}-validator.yaml"
                ;;
            both)
                echo "  Operator: ${OUTPUT_DIR}/${SANITIZED_CONTEXT}-operator.yaml"
                echo "  Validator: ${OUTPUT_DIR}/${SANITIZED_CONTEXT}-validator.yaml"
                ;;
        esac
        echo ""
        echo "Token validity: $TOKEN_DURATION"
    fi
    
    echo ""
    echo "Next steps:"
    if [[ "$ROLE" == "validator" ]]; then
        echo "  1. Test the kubeconfig: KUBECONFIG=${OUTPUT_DIR}/${SANITIZED_CONTEXT}-validator.yaml kubectl get ns"
        echo "  2. Run preflight check: python3 acm_switchover.py --validate-only --primary-context ${SANITIZED_CONTEXT}-validator@..."
    else
        echo "  1. Test the kubeconfig: KUBECONFIG=${OUTPUT_DIR}/${SANITIZED_CONTEXT}-operator.yaml kubectl get ns"
        echo "  2. Run preflight check: python3 acm_switchover.py --validate-only --primary-context ${SANITIZED_CONTEXT}-operator@..."
    fi
    echo ""
    echo "For multi-hub setup, run this script for each hub, then use"
    echo "generate-merged-kubeconfig.sh to create a single merged kubeconfig."
fi

echo ""
echo "Checks: $PASSED_CHECKS passed, $FAILED_CHECKS failed, $WARNING_CHECKS warnings"

# Exit with failure if any checks failed
if [[ $FAILED_CHECKS -gt 0 ]]; then
    exit 1
fi

exit 0
