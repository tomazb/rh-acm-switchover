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
        --state-file|--admin-kubeconfig|--output-dir)
            _acm_complete_files "$cur"
            return
            ;;
        --min-managed-clusters|--token-duration)
            return
            ;;
    esac

    # Support --flag=value style for common options
    if [[ "$cur" == --primary-context=* ]]; then
        local value="${cur#*=}"
        _acm_complete_contexts "--primary-context=" "$value"
        return
    fi
    if [[ "$cur" == --secondary-context=* ]]; then
        local value="${cur#*=}"
        _acm_complete_contexts "--secondary-context=" "$value"
        return
    fi
    if [[ "$cur" == --method=* ]]; then
        local value="${cur#*=}"
        _acm_complete_from_list "passive full" "--method=" "$value"
        return
    fi
    if [[ "$cur" == --activation-method=* ]]; then
        local value="${cur#*=}"
        _acm_complete_from_list "patch restore" "--activation-method=" "$value"
        return
    fi
    if [[ "$cur" == --old-hub-action=* ]]; then
        local value="${cur#*=}"
        _acm_complete_from_list "secondary decommission none" "--old-hub-action=" "$value"
        return
    fi
    if [[ "$cur" == --role=* ]]; then
        local value="${cur#*=}"
        _acm_complete_from_list "operator validator both" "--role=" "$value"
        return
    fi
    if [[ "$cur" == --log-format=* ]]; then
        local value="${cur#*=}"
        _acm_complete_from_list "text json" "--log-format=" "$value"
        return
    fi

    # Option list completion
    if [[ "$cur" == -* ]]; then
        local opts="--primary-context --secondary-context --validate-only --dry-run --decommission --setup --argocd-resume-only --restore-only --method --manage-auto-import-strategy --activation-method --min-managed-clusters --state-file --reset-state --old-hub-action --admin-kubeconfig --role --token-duration --output-dir --skip-kubeconfig-generation --include-decommission --skip-observability-checks --disable-observability-on-secondary --skip-gitops-check --skip-rbac-validation --argocd-manage --argocd-resume-on-failure --non-interactive --verbose -v --force --log-format --help -h"
        _acm_complete_from_list "$opts" "" "$cur"
        return
    fi
}

complete -F _acm_switchover_complete acm_switchover.py
