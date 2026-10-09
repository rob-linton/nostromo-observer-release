if [ "${NOSTROMO_LIVE_OPT_IN:-}" != "1" ]; then
  printf "%s\n" 'This helper can affect a running system. Review it in an isolated test account before setting NOSTROMO_LIVE_OPT_IN=1.' >&2
  return 78 2>/dev/null || exit 78
fi

# shellcheck shell=bash
#
# nostromo-oom-scope.sh — sourced by startup.sh, term/startup.sh and broker/startup.sh.
#
# Why (2026-10-09 13:42 AEDT): a global OOM killed ONE rustc, and the stack's scope
# (app-ghostty-surface-transient-*.scope) had systemd's default OOMPolicy=stop, so systemd
# stopped the whole scope: broker, term and all six crew died together. OOMPolicy cannot be
# changed on a live scope, so the script re-execs itself inside a fresh user scope with
# OOMPolicy=continue before it starts anything. Everything it launches inherits that scope.
#
# Skips (returns without re-exec): not Linux, no systemd-run or user manager, already inside
# a scope whose OOMPolicy is continue, inside a .service (its unit file owns the policy), or
# NOSTROMO_OOM_SCOPE already set (set by the re-exec itself, or `NOSTROMO_OOM_SCOPE=off` to
# opt out).
#
# Usage, right after `set -euo pipefail` and SCRIPT_DIR:
#   . "$REPO_ROOT/bin/nostromo-oom-scope.sh"; nostromo_oom_scope_reexec "$0" "$@"

nostromo_oom_scope_reexec() {
    local script="$1"; shift
    [ "$(uname -s)" = Linux ] || return 0
    [ -z "${NOSTROMO_OOM_SCOPE:-}" ] || return 0
    command -v systemd-run >/dev/null 2>&1 || return 0
    systemctl --user show-environment >/dev/null 2>&1 || return 0

    local unit policy
    unit=$(sed -n 's|^0::.*/||p' /proc/self/cgroup 2>/dev/null | head -n 1)
    case "$unit" in
        *.service) return 0 ;;
        *.scope)
            policy=$(systemctl --user show -p OOMPolicy --value "$unit" 2>/dev/null || true)
            if [ "$policy" = continue ]; then
                export NOSTROMO_OOM_SCOPE="$unit"
                return 0
            fi
            ;;
    esac

    export NOSTROMO_OOM_SCOPE="nostromo-stack-$(date -u +%Y%m%dT%H%M%SZ)-$$"
    echo "[oom-scope] ${unit:-?} has OOMPolicy=${policy:-unknown}; re-exec in $NOSTROMO_OOM_SCOPE.scope (OOMPolicy=continue)" >&2
    exec systemd-run --user --scope --quiet --collect -p OOMPolicy=continue \
        --unit="$NOSTROMO_OOM_SCOPE" -- bash "$script" "$@"
}
