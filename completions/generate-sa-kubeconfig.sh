# Bash completion for generate-sa-kubeconfig.sh
# shellcheck shell=bash

source "${BASH_SOURCE[0]%/*}/_acm_completion_lib.sh"

_generate_sa_kubeconfig_complete() {
    local cur prev
    COMPREPLY=()
    _acm_init_cur_prev

    case "$prev" in
        --context)
            _acm_complete_contexts "" "$cur"
            return
            ;;
        --kubeconfig)
            _acm_complete_files "$cur"
            return
            ;;
        --user|--token-duration)
            return
            ;;
    esac

    if [[ "$cur" == --context=* ]]; then
        local value="${cur#*=}"
        _acm_complete_contexts "--context=" "$value"
        return
    fi
    if [[ "$cur" == --kubeconfig=* ]]; then
        local value="${cur#*=}"
        _acm_complete_files "$value" "--kubeconfig="
        return
    fi

    if [[ "$cur" == -* ]]; then
        local opts="--kubeconfig --context --user --token-duration --help -h"
        _acm_complete_from_list "$opts" "" "$cur"
        return
    fi
}

complete -F _generate_sa_kubeconfig_complete generate-sa-kubeconfig.sh
