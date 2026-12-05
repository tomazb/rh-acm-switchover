# Bash completion for generate-merged-kubeconfig.sh
# shellcheck shell=bash

source "${BASH_SOURCE[0]%/*}/_acm_completion_lib.sh"

_generate_merged_kubeconfig_complete() {
    local cur prev
    COMPREPLY=()
    _acm_init_cur_prev

    case "$prev" in
        --admin-kubeconfig|--output)
            _acm_complete_files "$cur"
            return
            ;;
        --namespace|--token-duration)
            return
            ;;
    esac

    if [[ "$cur" == --admin-kubeconfig=* ]]; then
        local value="${cur#*=}"
        _acm_complete_files "$value" "--admin-kubeconfig="
        return
    fi
    if [[ "$cur" == --output=* ]]; then
        local value="${cur#*=}"
        _acm_complete_files "$value" "--output="
        return
    fi

    if [[ "$cur" == -* ]]; then
        local opts="--admin-kubeconfig --token-duration --output --namespace --managed-cluster --help -h"
        _acm_complete_from_list "$opts" "" "$cur"
        return
    fi
}

complete -F _generate_merged_kubeconfig_complete generate-merged-kubeconfig.sh
