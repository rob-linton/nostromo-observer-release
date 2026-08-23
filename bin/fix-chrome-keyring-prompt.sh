#!/usr/bin/env bash
if [ "${NOSTROMO_LIVE_OPT_IN:-}" != "1" ]; then
  printf "%s\n" 'This helper can affect a running system. Review it in an isolated test account before setting NOSTROMO_LIVE_OPT_IN=1.' >&2
  return 78 2>/dev/null || exit 78
fi

#
# fix-chrome-keyring-prompt.sh — stop Chrome's recurring "create a new keyring"
# popup on a headless/desktop-less login.
#
# THE PROBLEM. On a box where you did NOT log in through a display manager that
# runs pam_gnome_keyring (e.g. su, ssh+X, xrdp, a bare startx), no GNOME login
# keyring is ever created or unlocked. gnome-keyring-daemon may still be running
# and own org.freedesktop.secrets on the session bus, but there is no keyring
# behind it. Chrome, to store its "Safe Storage" os_crypt key, contacts the
# Secret Service, which has no collection to write to, so gnome-keyring re-pops
# "an application wants to create a new keyring" on EVERY launch. Each `claude`
# OAuth login opens a fresh Chrome, so the popup repeats endlessly.
#
# TWO BACKENDS NOW TRIGGER IT (Chrome 150, verified 2026-08-23):
#
#   1. The legacy libsecret path — selected by desktop-environment autodetect.
#      Suppressed by `--password-store=basic` (forces Chrome's built-in
#      obfuscated store instead of the Secret Service).
#
#   2. The NEW SecretPortalKeyProvider — an *additional* os_crypt key provider
#      gated by the `DbusSecretPortal` base::Feature (default-ON in modern
#      Chrome). It talks to org.freedesktop.portal.Secret -> xdg-desktop-portal
#      -> the gnome-keyring Secret impl, which drives the SAME CreateCollection +
#      Prompt (i.e. the same popup). **`--password-store=basic` does NOT gate
#      it** — that flag only chooses the legacy backend. So on Chrome 150 the old
#      basic-only fix stopped working. It is suppressed by
#      `--disable-features=DbusSecretPortal`.
#
#   Wire-proven on this box (dbus-monitor --session, real xvfb launches loading a
#   cookie page): with `--password-store=basic` ALONE, Chrome still fires
#   org.freedesktop.Secret.Service.CreateCollection + Secret.Prompt.Prompt +
#   org.freedesktop.portal.Secret.RetrieveSecret. Adding
#   `--disable-features=DbusSecretPortal` -> ZERO Secret/portal DBus calls for an
#   identical page load. The fingerprint of a machine that needs this is
#   `"os_crypt":{"portal":{"prev_init_success":false}}` in
#   ~/.config/google-chrome/Local State.
#
# THE FIX. Add BOTH `--password-store=basic --disable-features=DbusSecretPortal`
# to Chrome's launcher. We do this with a PER-USER launcher override in
# ~/.local/share/applications/, which takes precedence over the system
# /usr/share/applications/ copy AND survives Chrome package updates (editing the
# system file as root would be clobbered on the next update). Because `claude`
# opens URLs via xdg-open -> the default-browser .desktop, the override is on the
# exact path the OAuth flow uses. Modern Chrome ships under TWO launcher names
# (google-chrome.desktop and com.google.Chrome.desktop) and xdg may resolve to
# either, so we override EVERY Chrome/Chromium launcher present, not just one.
#
# SECURITY NOTE. `basic` means Chrome obfuscates its stored cookies/passwords
# instead of encrypting them via the keyring — the standard, accepted trade-off
# for a dev/OAuth browser on a single-user box. Disabling DbusSecretPortal only
# turns off one os_crypt key source; it does NOT weaken anything else.
#
# SCOPE. Run this AS YOURSELF (not sudo, not as another user): it writes only
# into your own $HOME and only quits your OWN Chrome (kills are scoped to your
# effective uid, so on a shared multi-user host it can never touch another
# operator's browser). Each login that sees the popup runs it once.
#
# Idempotent: it regenerates the overrides from the system .desktop files every
# run, so re-running never double-adds the flags.
#
# Usage:
#   bin/fix-chrome-keyring-prompt.sh              apply the fix + restart Chrome
#   bin/fix-chrome-keyring-prompt.sh --no-restart apply, but leave Chrome running
#   bin/fix-chrome-keyring-prompt.sh --dry-run    show what would change; write nothing
#   bin/fix-chrome-keyring-prompt.sh --help

set -euo pipefail

# The flags that stop BOTH keyring-prompt backends (see header).
CHROME_FLAGS="--password-store=basic --disable-features=DbusSecretPortal"

# --------------------------------------------------------------------------
# Flags.
# --------------------------------------------------------------------------
DRY_RUN=0
RESTART=1

usage() { sed -n '2,61p' "${BASH_SOURCE[0]}" | sed 's/^# \{0,1\}//'; }

while [ "$#" -gt 0 ]; do
  case "$1" in
    -n|--dry-run)    DRY_RUN=1 ;;
    --no-restart)    RESTART=0 ;;
    -h|--help)       usage; exit 0 ;;
    *) echo "fix-chrome-keyring-prompt.sh: unknown argument: $1 (see --help)" >&2; exit 2 ;;
  esac
  shift
done

# --------------------------------------------------------------------------
# Locate EVERY system Chrome (or Chromium) launcher to base overrides on. xdg
# may resolve the default browser to any of these names, and Chrome now installs
# under two (google-chrome.desktop + com.google.Chrome.desktop), so we override
# all that exist rather than just the first match.
# --------------------------------------------------------------------------
APPS_DIR="$HOME/.local/share/applications"
SRCS=()
for cand in \
    /usr/share/applications/google-chrome.desktop \
    /usr/share/applications/google-chrome-stable.desktop \
    /usr/share/applications/com.google.Chrome.desktop \
    /usr/share/applications/chromium.desktop \
    /usr/share/applications/chromium-browser.desktop \
    /usr/share/applications/org.chromium.Chromium.desktop ; do
  [ -f "$cand" ] && SRCS+=("$cand")
done

if [ "${#SRCS[@]}" -eq 0 ]; then
  echo "fix-chrome-keyring-prompt.sh: no Chrome/Chromium .desktop found in" \
       "/usr/share/applications — nothing to do." >&2
  echo "  (Chrome may not be installed for this login, or uses a nonstandard path.)" >&2
  exit 1
fi

# The chrome process name for `pkill -x` differs by binary: Google Chrome runs
# as `chrome`, Chromium as `chromium`/`chromium-browser`. Collect the set of
# process names implied by the launchers we are overriding.
declare -A PROCS=()
for src in "${SRCS[@]}"; do
  case "$(basename "$src")" in
    google-chrome*|com.google.Chrome*) PROCS[chrome]=1 ;;
    *chromium*|org.chromium.Chromium*) PROCS[chromium]=1 ;;
    *)                                 PROCS[chrome]=1 ;;
  esac
done

echo "flags to insert  : $CHROME_FLAGS"
echo "override dir     : $APPS_DIR"
echo "launchers found  : ${#SRCS[@]}"
echo "restart processes: ${!PROCS[*]} (own uid only)"
echo

# --------------------------------------------------------------------------
# Build each override: insert the flags after the binary on every Exec line
# (main entry + New Window / Incognito desktop actions). The sed captures
# `Exec=<first-token>` (the binary path, which contains no spaces) and appends
# the flags — so it works regardless of the exact binary path.
# --------------------------------------------------------------------------
mkdir -p "$APPS_DIR"
for src in "${SRCS[@]}"; do
  dst="$APPS_DIR/$(basename "$src")"
  new_content="$(sed -E "/^Exec=/ s#(^Exec=[^ ]+)#\1 ${CHROME_FLAGS}#" "$src")"

  echo "• $src"
  echo "  -> $dst"
  printf '%s\n' "$new_content" | grep -nE '^Exec=' | sed 's/^/      /'

  if [ "$DRY_RUN" = "1" ]; then
    continue
  fi
  printf '%s\n' "$new_content" > "$dst"
done

if [ "$DRY_RUN" = "1" ]; then
  echo
  echo "--dry-run: nothing written, Chrome not touched."
  exit 0
fi

echo
echo "wrote ${#SRCS[@]} override(s) into $APPS_DIR"

if command -v update-desktop-database >/dev/null 2>&1; then
  update-desktop-database "$APPS_DIR" 2>/dev/null || true
  echo "refreshed desktop database"
fi

# --------------------------------------------------------------------------
# Restart Chrome so the next launch picks up the flags. A Chrome started BEFORE
# the fix keeps the broken os_crypt state and new URLs route to it, so the fix
# only takes effect after the running instance is fully quit. Scoped to our own
# effective uid — never another user's browser.
# --------------------------------------------------------------------------
if [ "$RESTART" = "1" ]; then
  for proc in "${!PROCS[@]}"; do
    if pgrep -u "$(id -u)" -x "$proc" >/dev/null 2>&1; then
      pkill -u "$(id -u)" -x "$proc" 2>/dev/null || true
      echo "quit your running $proc (next launch uses the fixed flags)"
    else
      echo "no running $proc for your uid — nothing to restart"
    fi
  done
else
  echo "--no-restart: leaving Chrome running. It will keep prompting until you"
  echo "  fully quit it once (pkill -u \"\$(id -u)\" -x chrome); new launches are fixed."
fi

echo
echo "Done. The keyring popup should not reappear on the next Chrome launch."
