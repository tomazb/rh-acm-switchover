# Bash completion for acm_switchover.py
# shellcheck shell=bash

source "${BASH_SOURCE[0]%/*}/_acm_completion_lib.sh"

_acm_switchover_complete() {
    local cur prev
    COMPREPLY=()
    _acm_init_cur_prev

    # Value completions based on previous token
    case "$prev" in
        --primary-context|--secondary-context)
            _acm_complete_contexts "" "$cur"
            return
            ;;
        --method)
            _acm_complete_from_list "passive full" "" "$cur"
            return
            ;;
        --activation-method)
            _acm_complete_from_list "patch restore" "" "$cur"
            return
            ;;
        --managed-cluster-expectation-waiver-scope)
            _acm_complete_from_list "activation post_activation both" "" "$cur"
            return
            ;;
        --old-hub-action)
            _acm_complete_from_list "secondary decommission none" "" "$cur"
            return
            ;;
        --role)
            _acm_complete_from_list "operator validator both" "" "$cur"
            return
            ;;
        --log-format)
            _acm_complete_from_list "text json" "" "$cur"
            return
            ;;
        --state-file|--admin-kubeconfig|--output-dir|--report-dir)
            _acm_complete_files "$cur"
            return
            ;;
        --min-managed-clusters|--token-duration|--managed-cluster-expectation-waiver-actor|--managed-cluster-expectation-waiver-reason|--managed-cluster-expectation-waiver-request-id|--cleanup-repair-actor|--cleanup-repair-reason|--cleanup-repair-evidence|--cleanup-repair-run-id|--cleanup-repair-operation-id)
            return
            ;;
    esac

    # Support --flag=value style for options taking values
    case "$cur" in
        --primary-context=*)
            _acm_complete_contexts "--primary-context=" "${cur#*=}"
            return
            ;;
        --secondary-context=*)
            _acm_complete_contexts "--secondary-context=" "${cur#*=}"
            return
            ;;
        --method=*)
            _acm_complete_from_list "passive full" "--method=" "${cur#*=}"
            return
            ;;
        --activation-method=*)
            _acm_complete_from_list "patch restore" "--activation-method=" "${cur#*=}"
            return
            ;;
        --managed-cluster-expectation-waiver-scope=*)
            _acm_complete_from_list "activation post_activation both" "--managed-cluster-expectation-waiver-scope=" "${cur#*=}"
            return
            ;;
        --old-hub-action=*)
            _acm_complete_from_list "secondary decommission none" "--old-hub-action=" "${cur#*=}"
            return
            ;;
        --role=*)
            _acm_complete_from_list "operator validator both" "--role=" "${cur#*=}"
            return
            ;;
        --log-format=*)
            _acm_complete_from_list "text json" "--log-format=" "${cur#*=}"
            return
            ;;
        --state-file=*)
            _acm_complete_files "${cur#*=}" "--state-file="
            return
            ;;
        --admin-kubeconfig=*)
            _acm_complete_files "${cur#*=}" "--admin-kubeconfig="
            return
            ;;
        --output-dir=*)
            _acm_complete_files "${cur#*=}" "--output-dir="
            return
            ;;
        --report-dir=*)
            _acm_complete_files "${cur#*=}" "--report-dir="
            return
            ;;
        --min-managed-clusters=*|--token-duration=*|--managed-cluster-expectation-waiver-actor=*|--managed-cluster-expectation-waiver-reason=*|--managed-cluster-expectation-waiver-request-id=*|--cleanup-repair-actor=*|--cleanup-repair-reason=*|--cleanup-repair-evidence=*|--cleanup-repair-run-id=*|--cleanup-repair-operation-id=*)
            return
            ;;
    esac

    # Option list completion
    if [[ "$cur" == -* ]]; then
        local opts="--primary-context --secondary-context --validate-only --dry-run --decommission --setup --argocd-resume-only --restore-only --method --manage-auto-import-strategy --activation-method --min-managed-clusters --skip-managed-cluster-expectations --managed-cluster-expectation-waiver-scope --managed-cluster-expectation-waiver-actor --managed-cluster-expectation-waiver-reason --managed-cluster-expectation-waiver-request-id --repair-migration-cleanup --cleanup-repair-actor --cleanup-repair-reason --cleanup-repair-evidence --cleanup-repair-run-id --cleanup-repair-operation-id --state-file --report-dir --reset-state --old-hub-action --acknowledge-observability-not-migrated --admin-kubeconfig --role --token-duration --output-dir --skip-kubeconfig-generation --include-decommission --skip-observability-checks --disable-observability-on-secondary --skip-gitops-check --skip-rbac-validation --argocd-manage --argocd-resume-on-failure --non-interactive --verbose -v --force --log-format --help -h"
        _acm_complete_from_list "$opts" "" "$cur"
        return
    fi
}

complete -F _acm_switchover_complete acm_switchover.py
