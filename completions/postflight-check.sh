# Bash completion for postflight-check.sh
# shellcheck shell=bash

source "${BASH_SOURCE[0]%/*}/_acm_completion_lib.sh"

_postflight_check_complete() {
    local cur prev
    COMPREPLY=()
    _acm_init_cur_prev

    case "$prev" in
        --new-hub-context|--old-hub-context)
            _acm_complete_contexts "" "$cur"
            return
            ;;
    esac

    if [[ "$cur" == --new-hub-context=* ]]; then
        local value="${cur#*=}"
        _acm_complete_contexts "--new-hub-context=" "$value"
        return
    fi
    if [[ "$cur" == --old-hub-context=* ]]; then
        local value="${cur#*=}"
        _acm_complete_contexts "--old-hub-context=" "$value"
        return
    fi

    if [[ "$cur" == -* ]]; then
        local opts="--new-hub-context --old-hub-context --skip-gitops-check --help -h"
        _acm_complete_from_list "$opts" "" "$cur"
        return
    fi
}

complete -F _postflight_check_complete postflight-check.sh
