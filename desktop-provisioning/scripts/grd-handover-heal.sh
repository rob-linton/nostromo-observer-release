#!/bin/bash
if [ "${NOSTROMO_LIVE_OPT_IN:-}" != "1" ]; then
  printf "%s\n" 'This helper can affect a running system. Review it in an isolated test account before setting NOSTROMO_LIVE_OPT_IN=1.' >&2
  return 78 2>/dev/null || exit 78
fi

# grd-handover-heal — let RDP logins reach a GNOME remote session that is still
# running after the system gnome-remote-desktop service has restarted.
#
# Installed on each devbox VM by grd-handover-heal-install.sh as a root systemd
# service. Test: grd-handover-heal-selftest.sh.
#
# WHY (gnome-remote-desktop 50.2, Ubuntu 26.04; diagnosed 2026-09-28 on
# nodeb-operator1, recurred 2026-09-30):
#   A GNOME remote-login session runs `gnome-remote-desktop-daemon --handover`
#   as a *user* systemd service, outside the session's own scope. When the
#   system daemon (gnome-remote-desktop.service) restarts, which needrestart
#   does after routine library updates, the handover must claim its session's
#   hand-over object again. It identifies its session only with
#   sd_pid_get_session(getpid()), and that returns nothing for a user-service
#   process: "[DaemonHandover] Could not get session id". After that, an RDP
#   login authenticates, the system daemon queues a hand-over for the existing
#   session (HandoverIsWaiting=true), nothing claims it, and the login screen
#   comes back. The desktop keeps running, but nobody can reach it.
#
#   Restarting that user's handover service fixes it. At startup the handover
#   asks the system daemon for its hand-over (RequestHandover), and the system
#   side falls back to the caller's UID, finds the session and hands over the
#   waiting login. The restart never ends the session: grd logs a session out
#   only when it is a remote *greeter* session. The desktop is untouched.
#
# WHAT IT DOES: every INTERVAL seconds, for each hand-over object of a remote
# USER session (never a login-screen session) that has been waiting at least
# WAIT_S seconds, restart that user's gnome-remote-desktop-handover service, at
# most once per COOLDOWN_S per session. A healthy hand-over is claimed in well
# under a second, so a wait that long means the claim failed. Everything it does
# is logged to the journal: `journalctl -t grd-handover-heal`.
#
# Env (for tests): GRD_HEAL_INTERVAL GRD_HEAL_WAIT_S GRD_HEAL_COOLDOWN_S
# GRD_HEAL_DRY_RUN=1 (log only) GRD_HEAL_MAX_PASSES (0 = forever)
# GRD_HEAL_PATH (replaces PATH).
set -u
export PATH="${GRD_HEAL_PATH:-/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin}"

INTERVAL=${GRD_HEAL_INTERVAL:-2}
WAIT_S=${GRD_HEAL_WAIT_S:-3}
COOLDOWN_S=${GRD_HEAL_COOLDOWN_S:-30}
DRY_RUN=${GRD_HEAL_DRY_RUN:-0}
MAX_PASSES=${GRD_HEAL_MAX_PASSES:-0}
BUS=org.gnome.RemoteDesktop
IFACE=org.gnome.RemoteDesktop.Rdp.Handover

declare -A first_seen=() last_restart=()

log() { logger -t grd-handover-heal -- "$*"; }

restart_handover() {  # $1 = user name
    local user=$1 uid
    uid=$(id -u "$user") || return 1
    if [ "$DRY_RUN" = 1 ]; then
        log "dry-run: would restart gnome-remote-desktop-handover.service for $user"
        return 0
    fi
    sudo -u "$user" XDG_RUNTIME_DIR="/run/user/$uid" \
        DBUS_SESSION_BUS_ADDRESS="unix:path=/run/user/$uid/bus" \
        systemctl --user restart gnome-remote-desktop-handover.service
}

one_pass() {
    local now path sid waiting class remote user result
    local -A present=()
    now=$(date +%s)
    for path in $(busctl --system tree "$BUS" --list 2>/dev/null | grep -E '/Rdp/Handovers/session[0-9]+$'); do
        sid=${path##*/session}
        present[$sid]=1
        waiting=$(busctl --system get-property "$BUS" "$path" "$IFACE" HandoverIsWaiting 2>/dev/null | awk '{print $2}')
        if [ "$waiting" != true ]; then
            unset "first_seen[$sid]"
            continue
        fi
        [ -n "${first_seen[$sid]:-}" ] || first_seen[$sid]=$now
        [ $((now - first_seen[$sid])) -ge "$WAIT_S" ] || continue
        [ $((now - ${last_restart[$sid]:-0})) -ge "$COOLDOWN_S" ] || continue
        class=$(loginctl show-session "$sid" -p Class --value 2>/dev/null)
        remote=$(loginctl show-session "$sid" -p Remote --value 2>/dev/null)
        user=$(loginctl show-session "$sid" -p Name --value 2>/dev/null)
        [ "$class" = user ] && [ "$remote" = yes ] && [ -n "$user" ] || continue
        last_restart[$sid]=$now
        if restart_handover "$user"; then result=ok; else result="FAILED (exit $?)"; fi
        log "session $sid ($user): RDP hand-over waiting $((now - first_seen[$sid]))s with nothing claiming it;" \
            "restarted its gnome-remote-desktop-handover service: $result"
    done
    for sid in "${!first_seen[@]}"; do
        [ -n "${present[$sid]:-}" ] || unset "first_seen[$sid]"
    done
}

log "started: checking every ${INTERVAL}s; acts after ${WAIT_S}s waiting, at most once per ${COOLDOWN_S}s per session$([ "$DRY_RUN" = 1 ] && echo ' (dry run)')"
passes=0
while :; do
    one_pass
    passes=$((passes + 1))
    [ "$MAX_PASSES" -gt 0 ] && [ "$passes" -ge "$MAX_PASSES" ] && break
    sleep "$INTERVAL"
done
