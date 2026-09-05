#!/usr/bin/env bash
if [ "${NOSTROMO_LIVE_OPT_IN:-}" != "1" ]; then
  printf "%s\n" 'This helper can affect a running system. Review it in an isolated test account before setting NOSTROMO_LIVE_OPT_IN=1.' >&2
  return 78 2>/dev/null || exit 78
fi

#
# install-desktop.sh — RUN THIS FIRST, before install-claude.sh.
#
# Provisions the remote-desktop layer the reference box (reviewnode) uses so a human
# can reach a graphical session and complete Claude's OAuth `/login` (which needs
# a browser), and so the NOSTROMO Flutter `term/` GUI has a display.
#
# The reference is a MULTI-USER box: operator1..9, each with its OWN XFCE desktop
# served by TigerVNC on its own display/port (:N -> 590N), locked by username.
# xrdp is deliberately OFF; VNC is the mechanism.
#
#   display :1 = operator1 = port 5901
#   display :2 = operator2 = port 5902
#   ...        ...            ...
#   display :9 = operator9 = port 5909
#
# This is a BOX-PROVISIONING script: run it once as a sudo-capable user (or root).
# It is idempotent — safe to re-run. It NEVER sets or copies a password (the
# Golden Rule): each developerN mints their own VNC password with `vncpasswd`,
# and their own Linux login password is set by the admin out of band.
#
set -euo pipefail

# ── config (edit to taste) ──────────────────────────────────────────────────
DEV_USERS=(operator1 operator2 operator3 operator4 operator5 operator6 operator7 operator8 operator9)
GEOMETRY="1920x1080"
SESSION="xfce"
LOCALHOST="no"                       # "no" = bind all interfaces (reference: reachable over the WireGuard VPN)
SECURITY_TYPES="TLSVnc, VncAuth"     # VNC password carried over TLS
# extra groups to match the reference (only those that exist on the box are applied)
DEV_GROUPS=(sudo adm cdrom dip plugdev kvm lxd docker libvirt)
INSTALL_CONSOLE_MIRROR="${INSTALL_CONSOLE_MIRROR:-0}"   # 1 = also install lightdm + x11vnc :0 mirror on 5900

log()  { printf '\033[01;32m[install-desktop]\033[0m %s\n' "$*"; }
warn() { printf '\033[01;33m[install-desktop] WARN:\033[0m %s\n' "$*" >&2; }
die()  { printf '\033[01;31m[install-desktop] ERROR:\033[0m %s\n' "$*" >&2; exit 1; }

[ "$(uname -s)" = "Linux" ] || die "Linux only (got $(uname -s))."
command -v apt-get >/dev/null 2>&1 || die "This script targets Debian/Ubuntu (apt-get not found)."
# privileged-op wrapper: '' when root, else sudo
SUDO=""; [ "$(id -u)" -ne 0 ] && SUDO="sudo"
[ -n "$SUDO" ] && { $SUDO -n true 2>/dev/null || warn "sudo may prompt for a password during this run."; }
# run a command AS another user, whether we're root (runuser) or a sudo user (sudo -u)
run_as() { local u="$1"; shift; if [ "$(id -u)" -eq 0 ]; then runuser -u "$u" -- "$@"; else sudo -u "$u" "$@"; fi; }

# helper: derive the VNC display number from a developerN name (trailing digit)
dispnum() { local n="${1##*[!0-9]}"; printf '%s' "$n"; }

# ── 1. packages: XFCE + TigerVNC + fonts (NOT xrdp) ─────────────────────────
log "Installing XFCE + TigerVNC + fonts ..."
$SUDO apt-get update
$SUDO DEBIAN_FRONTEND=noninteractive apt-get install -y \
  xfce4 xfce4-goodies dbus-x11 x11-xserver-utils xfonts-base \
  tigervnc-standalone-server tigervnc-common tigervnc-tools \
  curl ca-certificates jq fonts-jetbrains-mono

# ── 2. make sure xrdp is NOT serving (reference has it masked) ──────────────
for u in xrdp.service xrdp-sesman.service; do
  if systemctl list-unit-files 2>/dev/null | grep -q "^$u"; then
    log "Masking $u (RDP is deliberately off; VNC is the mechanism)"
    $SUDO systemctl disable --now "$u" 2>/dev/null || true
    $SUDO systemctl mask "$u" 2>/dev/null || true
  fi
done

# ── 3. accounts: ensure operator1..9 exist, in the right groups, NOPASSWD sudo
log "Ensuring accounts + groups + passwordless sudo ..."
SUDOERS="/etc/sudoers.d/91-developers"
TMP_SUDOERS="$(mktemp)"
: > "$TMP_SUDOERS"
for u in "${DEV_USERS[@]}"; do
  if ! id "$u" >/dev/null 2>&1; then
    log "  creating $u (disabled password — admin sets the login password out of band)"
    $SUDO adduser --disabled-password --gecos "" "$u"
  fi
  for g in "${DEV_GROUPS[@]}"; do
    getent group "$g" >/dev/null 2>&1 && $SUDO usermod -aG "$g" "$u" 2>/dev/null || true
  done
  printf '%s ALL=(ALL) NOPASSWD:ALL\n' "$u" >> "$TMP_SUDOERS"
done
# install the sudoers file only if it validates (never break sudo)
if $SUDO visudo -cf "$TMP_SUDOERS" >/dev/null 2>&1; then
  $SUDO install -m 0440 -o root -g root "$TMP_SUDOERS" "$SUDOERS"
  log "  wrote $SUDOERS"
else
  warn "  generated sudoers failed validation — NOT installing it; fix DEV_USERS."
fi
rm -f "$TMP_SUDOERS"

# ── 4. TigerVNC global config: the display->user LOCK + session/geometry/security
log "Writing /etc/tigervnc/vncserver.users (the :N=developerN lock) ..."
$SUDO install -d -m 0755 /etc/tigervnc
USERS_TMP="$(mktemp)"
{
  echo "# TigerVNC User assignment  (managed by install-desktop.sh)"
  echo "# <display>=<username> — each display/port is locked to one account."
  echo
  for u in "${DEV_USERS[@]}"; do
    d="$(dispnum "$u")"; [ -n "$d" ] || { warn "no display digit in '$u' — skipping"; continue; }
    printf ':%s=%s\n' "$d" "$u"
  done
} > "$USERS_TMP"
[ -f /etc/tigervnc/vncserver.users ] && $SUDO cp -a /etc/tigervnc/vncserver.users "/etc/tigervnc/vncserver.users.bak.$(date +%s)"
$SUDO install -m 0644 -o root -g root "$USERS_TMP" /etc/tigervnc/vncserver.users
rm -f "$USERS_TMP"

log "Writing /etc/tigervnc/vncserver-config-defaults (session/geometry/security) ..."
DEF_TMP="$(mktemp)"
cat > "$DEF_TMP" <<EOF
# Managed by install-desktop.sh — global TigerVNC session defaults.
1;
\$session       = "$SESSION";
\$geometry      = "$GEOMETRY";
\$localhost     = "$LOCALHOST";           # "no" = reachable over the VPN (not just loopback)
\$SecurityTypes = "$SECURITY_TYPES";  # VNC password exchanged/carried over TLS
1;
EOF
[ -f /etc/tigervnc/vncserver-config-defaults ] && $SUDO cp -a /etc/tigervnc/vncserver-config-defaults "/etc/tigervnc/vncserver-config-defaults.bak.$(date +%s)"
$SUDO install -m 0644 -o root -g root "$DEF_TMP" /etc/tigervnc/vncserver-config-defaults
rm -f "$DEF_TMP"

# ── 5. systemd drop-in: respawn the desktop on VNC "Log Out" ────────────────
log "Installing tigervncserver@ restart drop-in ..."
$SUDO install -d -m 0755 /etc/systemd/system/tigervncserver@.service.d
DROPIN_TMP="$(mktemp)"
cat > "$DROPIN_TMP" <<'EOF'
# Managed by install-desktop.sh
[Service]
# A VNC "Log Out" ends the X session; without this the service would just die.
# Respawn so the desktop always comes back (logout == fresh desktop).
Restart=always
RestartSec=3
EOF
$SUDO install -m 0644 -o root -g root "$DROPIN_TMP" /etc/systemd/system/tigervncserver@.service.d/10-restart.conf
rm -f "$DROPIN_TMP"
$SUDO systemctl daemon-reload

# ── 6. Google Chrome + the keyring popup fix (per user) ─────────────────────
if command -v google-chrome >/dev/null 2>&1 || command -v google-chrome-stable >/dev/null 2>&1; then
  log "Google Chrome already installed."
else
  log "Installing Google Chrome (.deb) ..."
  TMP="$(mktemp -d)"
  if curl -fsSL -o "$TMP/chrome.deb" https://dl.google.com/linux/direct/google-chrome-stable_current_amd64.deb; then
    $SUDO apt-get install -y "$TMP/chrome.deb" || die "Chrome .deb install failed."
  else
    warn "Could not download Chrome; falling back to Firefox (keyring fix won't apply to it)."
    $SUDO apt-get install -y firefox || warn "Firefox install failed — install a browser manually."
  fi
  rm -rf "$TMP"
fi
# Chrome re-pops "create a keyring" on every launch in a headless/VNC session
# (no pam_gnome_keyring), and every `claude` OAuth login opens a fresh Chrome.
# Apply the no-keyring flags for EACH developerN (README §7).
if ls /usr/share/applications/google-chrome*.desktop >/dev/null 2>&1; then
  log "Applying Chrome keyring fix for each user ..."
  for u in "${DEV_USERS[@]}"; do
    id "$u" >/dev/null 2>&1 || continue
    run_as "$u" bash -s <<'PERUSER'
set -e
FLAGS='--password-store=basic --disable-features=DbusSecretPortal'
mkdir -p "$HOME/.local/share/applications"
for d in google-chrome com.google.Chrome; do
  [ -f "/usr/share/applications/$d.desktop" ] &&
    sed -E "/^Exec=/ s#(^Exec=[^ ]+)#\1 $FLAGS#" \
      "/usr/share/applications/$d.desktop" > "$HOME/.local/share/applications/$d.desktop"
done
update-desktop-database "$HOME/.local/share/applications" 2>/dev/null || true
PERUSER
  done
fi

# ── 6b. Slack desktop client (official snap; global, sign-in is per-user) ───
# Installed system-wide: shared runtime under /snap/slack, launcher on every
# user's PATH, menu entry for every developerN. Each user signs into their OWN
# workspaces on first launch (~/snap/slack) — no shared sessions.
if ! command -v snap >/dev/null 2>&1; then
  log "Installing snapd (needed for the Slack client) ..."
  $SUDO apt-get install -y snapd || warn "snapd install failed — skipping Slack."
fi
if command -v snap >/dev/null 2>&1; then
  if snap list slack >/dev/null 2>&1; then
    log "Slack already installed ($(snap list slack 2>/dev/null | awk 'NR==2{print $2}'))."
  else
    log "Installing Slack (official snap). snapd may self-update first — can take a minute."
    $SUDO snap install slack || warn "Slack snap didn't finish cleanly — check 'snap changes'; non-fatal."
  fi
else
  warn "snapd unavailable — skipping Slack (run 'sudo snap install slack' later)."
fi

# ── 7. enable per-user VNC instances; start the ones whose password exists ──
log "Enabling tigervncserver@ instances ..."
PENDING=()
for u in "${DEV_USERS[@]}"; do
  id "$u" >/dev/null 2>&1 || continue
  d="$(dispnum "$u")"; [ -n "$d" ] || continue
  home="$(getent passwd "$u" | cut -d: -f6)"
  $SUDO install -d -m 0700 -o "$u" -g "$u" "$home/.vnc"
  $SUDO systemctl enable "tigervncserver@:$d.service" >/dev/null 2>&1 || true
  if $SUDO test -f "$home/.vnc/passwd"; then
    $SUDO systemctl restart "tigervncserver@:$d.service" 2>/dev/null \
      && log "  :$d ($u) started on port 590$d" \
      || warn "  :$d ($u) failed to start — check: journalctl -u tigervncserver@:$d"
  else
    PENDING+=("$u:$d")
    warn "  :$d ($u) has no ~/.vnc/passwd yet — NOT started (VncAuth needs it)."
  fi
done

# ── 8. OPTIONAL: physical-console mirror (lightdm :0 -> x11vnc on 5900) ──────
if [ "$INSTALL_CONSOLE_MIRROR" = "1" ]; then
  log "Installing physical-console mirror (lightdm + x11vnc on :0/5900) ..."
  $SUDO DEBIAN_FRONTEND=noninteractive apt-get install -y lightdm xorg x11vnc
  $SUDO systemctl set-default graphical.target
  if $SUDO test -f /etc/x11vnc.pass; then
    SVC_TMP="$(mktemp)"
    cat > "$SVC_TMP" <<'EOF'
[Unit]
Description=x11vnc mirror of the physical console display :0
After=lightdm.service graphical.target
Wants=graphical.target
[Service]
Type=simple
ExecStart=/usr/bin/x11vnc -display :0 -auth /var/run/lightdm/root/:0 \
  -rfbauth /etc/x11vnc.pass -rfbport 5900 -shared -forever -noxdamage \
  -o /var/log/x11vnc.log
Restart=always
RestartSec=5
[Install]
WantedBy=graphical.target
EOF
    $SUDO install -m 0644 -o root -g root "$SVC_TMP" /etc/systemd/system/x11vnc-console.service
    rm -f "$SVC_TMP"
    $SUDO systemctl daemon-reload
    $SUDO systemctl enable --now x11vnc-console.service || warn "console mirror failed to start"
  else
    warn "Skipping console mirror: create the admin password first:"
    warn "    sudo x11vnc -storepasswd '<pass>' /etc/x11vnc.pass"
    warn "  then re-run with INSTALL_CONSOLE_MIRROR=1."
  fi
fi

# ── 9. report ───────────────────────────────────────────────────────────────
IP="$(hostname -I 2>/dev/null | awk '{print $1}')"
echo
log "VNC desktop provisioned on $(hostname). Instances:"
for u in "${DEV_USERS[@]}"; do
  id "$u" >/dev/null 2>&1 || continue
  d="$(dispnum "$u")"
  printf '   %-12s -> :%s  port 590%s  %s\n' "$u" "$d" "$d" \
    "$(systemctl is-active "tigervncserver@:$d.service" 2>/dev/null)"
done
cat <<NEXT

── VNC READY ─────────────────────────────────────────────────────────────────
 Each developerN reaches THEIR OWN desktop over VNC (TLS-encrypted):
      host: ${IP:-<box-vpn-ip>}   port: 590N   (operator1 -> 5901, … operator9 -> 5909)
 Use a TLS-capable VNC client (TigerVNC Viewer, Remmina w/ VNC+TLS).

 🔑 GOLDEN RULE — each user sets THEIR OWN VNC password (never shared/copied):
      developerN\$  vncpasswd                         # writes ~/.vnc/passwd (0600)
      developerN\$  sudo systemctl restart tigervncserver@:N
NEXT
if [ "${#PENDING[@]}" -gt 0 ]; then
  echo " ⏳ Not started yet (need a vncpasswd first): ${PENDING[*]}"
fi
cat <<'NEXT'

 THEN, inside your VNC desktop, open a terminal and:
   1.  bash install-claude.sh          # installs Claude + puts it on PATH
   2.  source ~/.bashrc ; claude       # /login → Chrome opens for OAuth (silenced)
   3.  claude  →  "Read SETUP-SERVER.md and carry it out."

 ⚠ SECURITY: $localhost="no" binds VNC on ALL interfaces. The reference box is
   only reachable over its WireGuard VPN (wg0) with no public exposure. Run this
   ONLY on a box whose network is a trusted VPN, or set $localhost="yes" (in this
   script) and SSH-tunnel:  ssh -L 590N:localhost:590N <box>
──────────────────────────────────────────────────────────────────────────────
NEXT
