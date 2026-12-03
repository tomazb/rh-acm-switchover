# Bash completion for discover-hub.sh
# shellcheck shell=bash

source "${BASH_SOURCE[0]%/*}/_acm_completion_lib.sh"

_discover_hub_complete() {
    local cur prev
    COMPREPLY=()
    _acm_init_cur_prev

    case "$prev" in
        --contexts)
            _acm_complete_contexts "" "$cur"
            return
            ;;
        --timeout)
            # numeric timeout, no suggestions
            return
            ;;
    esac

    if [[ "$cur" == --contexts=* ]]; then
        local value="${cur#*=}"
        _acm_complete_contexts "--contexts=" "$value"
        return
    fi

    if [[ "$cur" == -* ]]; then
        local opts="--auto --contexts --run --verbose -v --timeout --help -h"
        _acm_complete_from_list "$opts" "" "$cur"
        return
    fi
}

complete -F _discover_hub_complete discover-hub.sh
