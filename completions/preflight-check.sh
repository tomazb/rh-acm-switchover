# Bash completion for preflight-check.sh
# shellcheck shell=bash

source "${BASH_SOURCE[0]%/*}/_acm_completion_lib.sh"

_preflight_check_complete() {
    local cur prev
    COMPREPLY=()
    _acm_init_cur_prev

    case "$prev" in
        --primary-context|--secondary-context)
            _acm_complete_contexts "" "$cur"
            return
            ;;
        --method)
            _acm_complete_from_list "passive full" "" "$cur"
            return
            ;;
    esac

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

    if [[ "$cur" == -* ]]; then
        local opts="--primary-context --secondary-context --method --skip-gitops-check --help -h"
        _acm_complete_from_list "$opts" "" "$cur"
        return
    fi
}

complete -F _preflight_check_complete preflight-check.sh
