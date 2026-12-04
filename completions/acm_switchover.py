# Bash completion for acm_switchover.py
# shellcheck shell=bash

source "${BASH_SOURCE[0]%/*}/_acm_completion_lib.sh"

_acm_switchover_complete() {
    local cur prev opt val prefix
    COMPREPLY=()
    cur="${COMP_WORDS[COMP_CWORD]}"
    prev=""
    if (( COMP_CWORD >= 1 )); then
        prev="${COMP_WORDS[COMP_CWORD-1]}"
    fi

    opt=""
    val="$cur"
    prefix=""
    if [[ "$cur" == "=" && -n "$prev" ]]; then
        opt="$prev"
        val=""
    elif [[ "$prev" == "=" ]] && (( COMP_CWORD >= 2 )); then
        opt="${COMP_WORDS[COMP_CWORD-2]}"
    elif [[ "$cur" == --*=* ]]; then
        opt="${cur%%=*}"
        val="${cur#*=}"
        prefix="${opt}="
    else
        opt="$prev"
    fi

    # Value completions for the active option
    case "$opt" in
        --primary-context|--secondary-context)
            _acm_complete_from_list "$(_acm_get_contexts)" "$val" "$prefix"
            return
            ;;
        --method)
            _acm_complete_from_list "passive full" "$val" "$prefix"
            return
            ;;
        --activation-method)
            _acm_complete_from_list "patch restore" "$val" "$prefix"
            return
            ;;
        --managed-cluster-expectation-waiver-scope)
            _acm_complete_from_list "activation post_activation both" "$val" "$prefix"
            return
            ;;
        --old-hub-action)
            _acm_complete_from_list "secondary decommission none" "$val" "$prefix"
            return
            ;;
        --role)
            _acm_complete_from_list "operator validator both" "$val" "$prefix"
            return
            ;;
        --log-format)
            _acm_complete_from_list "text json" "$val" "$prefix"
            return
            ;;
        --state-file|--admin-kubeconfig)
            _acm_complete_files "$val" "$prefix"
            return
            ;;
        --report-dir|--output-dir)
            _acm_complete_dirs "$val" "$prefix"
            return
            ;;
        --min-managed-clusters|--token-duration|--managed-cluster-expectation-waiver-actor|--managed-cluster-expectation-waiver-reason|--managed-cluster-expectation-waiver-request-id|--cleanup-repair-actor|--cleanup-repair-reason|--cleanup-repair-evidence|--cleanup-repair-run-id|--cleanup-repair-operation-id)
            return
            ;;
    esac

    # Option list completion
    if [[ "$cur" == -* ]]; then
        local opts="--primary-context --secondary-context --validate-only --dry-run --decommission --setup --argocd-resume-only --restore-only --method --manage-auto-import-strategy --activation-method --min-managed-clusters --skip-managed-cluster-expectations --managed-cluster-expectation-waiver-scope --managed-cluster-expectation-waiver-actor --managed-cluster-expectation-waiver-reason --managed-cluster-expectation-waiver-request-id --repair-migration-cleanup --cleanup-repair-actor --cleanup-repair-reason --cleanup-repair-evidence --cleanup-repair-run-id --cleanup-repair-operation-id --state-file --report-dir --reset-state --old-hub-action --acknowledge-observability-not-migrated --admin-kubeconfig --role --token-duration --output-dir --skip-kubeconfig-generation --include-decommission --skip-observability-checks --disable-observability-on-secondary --skip-gitops-check --skip-rbac-validation --argocd-manage --argocd-resume-on-failure --non-interactive --verbose -v --force --log-format --help -h"
        _acm_complete_from_list "$opts"
        return
    fi
}

complete -F _acm_switchover_complete acm_switchover.py
