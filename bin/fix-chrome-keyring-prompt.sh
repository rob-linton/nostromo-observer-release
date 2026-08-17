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
# behind it. Chrome, to encrypt its "Safe Storage" key, tries the Secret Service
# (the gnome-libsecret backend on XFCE/unknown desktops), that init FAILS
# (`os_crypt.<...>.prev_init_success:false` in ~/.config/google-chrome/Local
# State), and so Chrome re-prompts "an application wants to create a new keyring"
# on EVERY launch. Each `claude` OAuth login opens a fresh Chrome, so the popup
# repeats endlessly.
#
# THE FIX. Add `--password-store=basic` to Chrome's launcher so it uses its
# built-in (obfuscated) store and never touches the Secret Service — no keyring,
# no prompt. We do this with a PER-USER launcher override in
# ~/.local/share/applications/, which takes precedence over the system
# /usr/share/applications/ copy AND survives Chrome package updates (editing the
# system file as root would be clobbered on the next update). Because `claude`
# opens URLs via xdg-open -> the default-browser .desktop, the override is on the
# exact path the OAuth flow uses.
#
# SECURITY NOTE. `basic` means Chrome obfuscates its stored cookies/passwords
# instead of encrypting them via the keyring — the standard, accepted trade-off
# for a dev/OAuth browser on a single-user box. It does NOT weaken anything else.
#
# SCOPE. Run this AS YOURSELF (not sudo, not as another user): it writes only
# into your own $HOME and only quits your OWN Chrome (kills are scoped to your
# effective uid, so on a shared multi-user host it can never touch another
# operator's browser). Each login that sees the popup runs it once.
#
# Idempotent: it regenerates the override from the system .desktop every run, so
# re-running never double-adds the flag.
#
# Usage:
#   bin/fix-chrome-keyring-prompt.sh              apply the fix + restart Chrome
#   bin/fix-chrome-keyring-prompt.sh --no-restart apply, but leave Chrome running
#   bin/fix-chrome-keyring-prompt.sh --dry-run    show what would change; write nothing
#   bin/fix-chrome-keyring-prompt.sh --help

set -euo pipefail

# --------------------------------------------------------------------------
# Flags.
# --------------------------------------------------------------------------
DRY_RUN=0
RESTART=1

usage() { sed -n '2,42p' "${BASH_SOURCE[0]}" | sed 's/^# \{0,1\}//'; }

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
# Locate the system Chrome (or Chromium) launcher to base the override on.
# --------------------------------------------------------------------------
APPS_DIR="$HOME/.local/share/applications"
SRC=""
for cand in \
    /usr/share/applications/google-chrome.desktop \
    /usr/share/applications/google-chrome-stable.desktop \
    /usr/share/applications/chromium.desktop \
    /usr/share/applications/chromium-browser.desktop ; do
  if [ -f "$cand" ]; then SRC="$cand"; break; fi
done

if [ -z "$SRC" ]; then
  echo "fix-chrome-keyring-prompt.sh: no Chrome/Chromium .desktop found in" \
       "/usr/share/applications — nothing to do." >&2
  echo "  (Chrome may not be installed for this login, or uses a nonstandard path.)" >&2
  exit 1
fi

DST="$APPS_DIR/$(basename "$SRC")"

# The chrome process name for `pkill -x` differs by binary: Google Chrome runs
# as `chrome`, Chromium as `chromium`/`chromium-browser`. Derive from the source
# launcher's basename so the restart matches whatever is actually installed.
case "$(basename "$SRC")" in
  google-chrome*) CHROME_PROC="chrome" ;;
  chromium*)      CHROME_PROC="chromium" ;;
  *)              CHROME_PROC="chrome" ;;
esac

# --------------------------------------------------------------------------
# Build the override: insert --password-store=basic after the binary on every
# Exec line (main entry + New Window / Incognito desktop actions). The sed
# captures `Exec=<first-token>` (the binary path, which contains no spaces) and
# appends the flag — so it works regardless of the exact binary path.
# --------------------------------------------------------------------------
NEW_CONTENT="$(sed -E '/^Exec=/ s#(^Exec=[^ ]+)#\1 --password-store=basic#' "$SRC")"

echo "source launcher : $SRC"
echo "override target : $DST"
echo "restart process : ${CHROME_PROC} (own uid only)"
echo
echo "Exec lines after fix:"
printf '%s\n' "$NEW_CONTENT" | grep -nE '^Exec=' | sed 's/^/  /'

if [ "$DRY_RUN" = "1" ]; then
  echo
  echo "--dry-run: nothing written, Chrome not touched."
  exit 0
fi

# --------------------------------------------------------------------------
# Write the override + refresh the desktop database.
# --------------------------------------------------------------------------
mkdir -p "$APPS_DIR"
printf '%s\n' "$NEW_CONTENT" > "$DST"
echo
echo "wrote $DST"

if command -v update-desktop-database >/dev/null 2>&1; then
  update-desktop-database "$APPS_DIR" 2>/dev/null || true
  echo "refreshed desktop database"
fi

# --------------------------------------------------------------------------
# Restart Chrome so the next launch picks up the flag. A Chrome started BEFORE
# the fix keeps the broken os_crypt state and new URLs route to it, so the fix
# only takes effect after the running instance is fully quit. Scoped to our own
# effective uid — never another user's browser.
# --------------------------------------------------------------------------
if [ "$RESTART" = "1" ]; then
  if pgrep -u "$(id -u)" -x "$CHROME_PROC" >/dev/null 2>&1; then
    pkill -u "$(id -u)" -x "$CHROME_PROC" 2>/dev/null || true
    echo "quit your running $CHROME_PROC (next launch uses --password-store=basic)"
  else
    echo "no running $CHROME_PROC for your uid — nothing to restart"
  fi
else
  echo "--no-restart: leaving Chrome running. It will keep prompting until you"
  echo "  fully quit it once (pkill -u \"\$(id -u)\" -x $CHROME_PROC); new launches are fixed."
fi

echo
echo "Done. The keyring popup should not reappear on the next Chrome launch."
