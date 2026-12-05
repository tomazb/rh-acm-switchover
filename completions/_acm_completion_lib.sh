#!/usr/bin/env bash
# shellcheck shell=bash
# Shared helpers for ACM Switchover bash completions.
# Features:
# - CLI autodetection (prefers oc, falls back to kubectl)
# - 60s user-private context cache with synchronous refresh on expiry
# - Literal prefix helpers for generating completion lists

# TTL for caching kubeconfig contexts (seconds). Override with ACM_CONTEXT_CACHE_TTL.
_ACM_CONTEXT_CACHE_TTL="${ACM_CONTEXT_CACHE_TTL:-60}"
[[ "$_ACM_CONTEXT_CACHE_TTL" =~ ^[0-9]+$ ]] || _ACM_CONTEXT_CACHE_TTL=60

_acm_cache_dir_path() {
    if [[ -n "${XDG_CACHE_HOME:-}" ]]; then
        printf '%s\n' "${XDG_CACHE_HOME%/}/acm_switchover_completion"
    elif [[ -n "${HOME:-}" ]]; then
        printf '%s\n' "${HOME%/}/.cache/acm_switchover_completion"
    else
        local uid
        uid="${EUID:-$(id -u)}"
        printf '%s\n' "${TMPDIR:-/tmp}/acm_switchover_completion_${uid}"
    fi
}

_acm_stat_mode() {
    local target="$1"
    stat -c '%a' "$target" 2>/dev/null || stat -f '%Lp' "$target" 2>/dev/null
}

_acm_stat_mtime() {
    local target="$1"
    stat -c '%Y' "$target" 2>/dev/null || stat -f '%m' "$target" 2>/dev/null || echo 0
}

_acm_ensure_cache_dir() {
    local dir="$1" mode
    [[ -n "$dir" && ! -L "$dir" ]] || return 1
    if [[ ! -e "$dir" ]]; then
        (umask 077 && mkdir -p "$dir") 2>/dev/null || return 1
    fi
    [[ -d "$dir" && ! -L "$dir" && -O "$dir" ]] || return 1
    mode=$(_acm_stat_mode "$dir") || return 1
    [[ "$mode" =~ ^[0-7]+$ ]] || return 1
    if (( (8#$mode & 8#7777) != 8#0700 )); then
        chmod 00700 "$dir" 2>/dev/null || return 1
        mode=$(_acm_stat_mode "$dir") || return 1
        [[ "$mode" =~ ^[0-7]+$ ]] || return 1
        (( (8#$mode & 8#7777) == 8#0700 )) || return 1
    fi
    [[ -r "$dir" && -w "$dir" && -x "$dir" ]] || return 1
    return 0
}

_acm_is_safe_cache_file() {
    local file="$1" mode
    [[ -f "$file" && ! -L "$file" && -O "$file" && -r "$file" ]] || return 1
    mode=$(_acm_stat_mode "$file") || return 1
    [[ "$mode" =~ ^[0-7]+$ ]] || return 1
    (( (8#$mode & 8#7022) == 0 )) || return 1
    return 0
}

_acm_cache_key() {
    local cli="$1"
    local raw="${KUBECONFIG:-${HOME:-}/.kube/config}"
    local normalized="" entry rest="$raw"
    while :; do
        if [[ "$rest" == *:* ]]; then
            entry="${rest%%:*}"
            rest="${rest#*:}"
        else
            entry="$rest"
            rest=""
        fi
        if [[ -n "$entry" ]]; then
            if [[ "$entry" != /* ]]; then
                entry="${PWD%/}/${entry}"
            fi
            if [[ -n "$normalized" ]]; then
                normalized+=":"
            fi
            normalized+="$entry"
        fi
        [[ -z "$rest" ]] && break
    done
    local cksum_out crc size _
    cksum_out="$(printf '%s\0%s' "$cli" "$normalized" | cksum 2>/dev/null)" || return 1
    local IFS=$' \t\n'
    read -r crc size _ <<< "$cksum_out" || return 1
    [[ "$crc" =~ ^[0-9]+$ && "$size" =~ ^[0-9]+$ ]] || return 1
    printf '%s_%s\n' "$crc" "$size"
}

_acm_init_cur_prev() {
    local cword="${COMP_CWORD:-0}"
    [[ "$cword" =~ ^[0-9]+$ ]] || cword=0
    cur="${COMP_WORDS[cword]:-}"
    prev=""
    if (( cword >= 1 )); then
        prev="${COMP_WORDS[cword-1]:-}"
    fi
    if [[ "$cur" == "=" && "$cword" -ge 2 && "$prev" == --* ]]; then
        cur=""
    elif [[ "$prev" == "=" && "$cword" -ge 3 && "${COMP_WORDS[cword-2]:-}" == --* ]]; then
        prev="${COMP_WORDS[cword-2]:-}"
    fi
}

# Detect cluster CLI. Exports ACM_CLI_BIN and ACM_CLI_NAME.
_acm_detect_cli() {
    if [[ -n "${ACM_CLI_BIN:-}" ]] && command -v "$ACM_CLI_BIN" >/dev/null 2>&1; then
        return 0
    fi

    if command -v oc >/dev/null 2>&1; then
        ACM_CLI_BIN="oc"
        ACM_CLI_NAME="OpenShift CLI"
        return 0
    fi

    if command -v kubectl >/dev/null 2>&1; then
        ACM_CLI_BIN="kubectl"
        ACM_CLI_NAME="Kubernetes CLI"
        return 0
    fi

    return 1
}

_acm_query_contexts_direct() {
    local raw_output
    raw_output="$("$ACM_CLI_BIN" config get-contexts -o name 2>/dev/null)" || return 0
    [[ -n "$raw_output" ]] || return 0
    printf '%s\n' "$raw_output" | sort -u || true
}

# Refresh contexts cache synchronously.
_acm_refresh_context_cache() {
    local cli="$1" cache_file="$2"
    local cache_dir tmp_file raw_output
    cache_dir="${cache_file%/*}"
    _acm_ensure_cache_dir "$cache_dir" || return 1
    [[ ! -L "${cache_file}" ]] || return 1

    if ! command -v "$cli" >/dev/null 2>&1; then
        return 1
    fi

    raw_output="$("$cli" config get-contexts -o name 2>/dev/null)" || return 1
    tmp_file="$(umask 077 && mktemp "${cache_dir}/.contexts.XXXXXX" 2>/dev/null)" || return 1

    if [[ -n "${raw_output}" ]]; then
        if ! printf '%s\n' "${raw_output}" | sort -u >"${tmp_file}" 2>/dev/null; then
            rm -f "${tmp_file}"
            return 1
        fi
    else
        if ! : >"${tmp_file}" 2>/dev/null; then
            rm -f "${tmp_file}"
            return 1
        fi
    fi

    if [[ -L "${cache_file}" ]] || ! mv -f "${tmp_file}" "${cache_file}" 2>/dev/null; then
        rm -f "${tmp_file}"
        return 1
    fi
    return 0
}

# Get contexts with 60s TTL cache. Refreshes synchronously when missing or stale.
_acm_get_contexts() {
    if ! _acm_detect_cli; then
        return 0
    fi

    local cache_dir cache_key cache_file
    cache_dir="$(_acm_cache_dir_path)"
    if ! _acm_ensure_cache_dir "$cache_dir"; then
        _acm_query_contexts_direct
        return 0
    fi

    if ! cache_key="$(_acm_cache_key "$ACM_CLI_BIN")" || [[ -z "$cache_key" ]]; then
        _acm_query_contexts_direct
        return 0
    fi

    cache_file="${cache_dir}/contexts_${cache_key}.txt"
    if [[ -e "${cache_file}" || -L "${cache_file}" ]] && ! _acm_is_safe_cache_file "${cache_file}"; then
        _acm_query_contexts_direct
        return 0
    fi

    local now mtime age
    now=$(date +%s 2>/dev/null || echo 0)
    mtime=$(_acm_stat_mtime "${cache_file}")
    if [[ "$now" =~ ^[0-9]+$ && "$mtime" =~ ^[0-9]+$ ]]; then
        age=$((now - mtime))
    else
        age="${_ACM_CONTEXT_CACHE_TTL}"
    fi

    # Refresh synchronously when cache is absent or expired.
    if [[ ! -f "${cache_file}" ]] || (( age < 0 || age >= _ACM_CONTEXT_CACHE_TTL )); then
        if ! _acm_refresh_context_cache "$ACM_CLI_BIN" "${cache_file}"; then
            _acm_query_contexts_direct
            return 0
        fi
    fi

    local cached_content
    if _acm_is_safe_cache_file "${cache_file}" && cached_content="$(cat "${cache_file}" 2>/dev/null)"; then
        if [[ -n "$cached_content" ]]; then
            printf '%s\n' "$cached_content"
        fi
        return 0
    fi

    _acm_query_contexts_direct
}

# Complete from a whitespace-separated list using literal prefix matching.
_acm_complete_from_list() {
    local list="$1" prefix="${2:-}" cur
    if [[ $# -ge 3 ]]; then
        cur="$3"
    else
        cur="${COMP_WORDS[${COMP_CWORD:-0}]:-}"
    fi
    local -a items=()
    local item
    local IFS=$' \t\n'
    COMPREPLY=()
    read -r -d '' -a items < <(printf '%s\0' "$list") || true
    for item in "${items[@]}"; do
        [[ -z "$item" ]] && continue
        if [[ "$item" == "${cur}"* ]]; then
            COMPREPLY+=("${prefix}${item}")
        fi
    done
}

# Complete kubeconfig contexts using literal line-by-line prefix matching.
_acm_complete_contexts() {
    local prefix="${1:-}" cur
    if [[ $# -ge 2 ]]; then
        cur="$2"
    else
        cur="${COMP_WORDS[${COMP_CWORD:-0}]:-}"
    fi
    local item
    COMPREPLY=()
    while IFS= read -r item; do
        [[ -z "$item" ]] && continue
        if [[ "$item" == "${cur}"* ]]; then
            COMPREPLY+=("${prefix}${item}")
        fi
    done < <(_acm_get_contexts)
}

# Complete file paths (for state files, etc.).
_acm_complete_files() {
    local cur prefix="${2:-}" item
    if [[ $# -ge 1 ]]; then
        cur="$1"
    else
        cur="${COMP_WORDS[${COMP_CWORD:-0}]:-}"
    fi
    COMPREPLY=()
    while IFS= read -r item; do
        [[ -z "$item" ]] && continue
        COMPREPLY+=("${prefix}${item}")
    done < <(compgen -f -- "$cur")
}
