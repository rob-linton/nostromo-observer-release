#!/usr/bin/env bash
if [ "${NOSTROMO_LIVE_OPT_IN:-}" != "1" ]; then
  printf "%s\n" 'This helper can affect a running system. Review it in an isolated test account before setting NOSTROMO_LIVE_OPT_IN=1.' >&2
  return 78 2>/dev/null || exit 78
fi

# PHASE 1 of 2 - base OS + GNOME + GNOME Remote Desktop ONLY.
# Install and TEST RDP before spending 20+ minutes on toolchains.
#   sudo DEVUSER=developer ./provision-desktop.sh
# RDP password is read from /root/.devpass (0600).
set -euo pipefail

DEVUSER="${DEVUSER:-developer}"
PASSFILE="${PASSFILE:-/root/.devpass}"
LOG_MARK(){ echo; echo "########## $* ##########"; }
export DEBIAN_FRONTEND=noninteractive NEEDRESTART_MODE=a NEEDRESTART_SUSPEND=1
APT_OPTS=(-y -o Dpkg::Options::=--force-confdef -o Dpkg::Options::=--force-confold)
id "$DEVUSER" >/dev/null 2>&1 || { echo "ERROR: user $DEVUSER missing"; exit 1; }

################################################################ 1. base
LOG_MARK "1/3 base packages"
apt-get update
apt-get "${APT_OPTS[@]}" upgrade
apt-get "${APT_OPTS[@]}" install curl wget git ca-certificates gnupg jq \
  net-tools openssh-server qemu-guest-agent
systemctl enable --now qemu-guest-agent || true

# --- swap: at least as much as RAM ------------------------------------------
# The Ubuntu cloud image ships with NO swap at all. Size from the allocated RAM
# rounded UP to a whole GiB, not from MemTotal -- MemTotal is a little lower
# than the allocation (kernel reserved), so sizing on it leaves swap marginally
# SMALLER than RAM.
SWAPFILE=/swap.img
MEM_MIB=$(awk '/MemTotal/{printf "%d", $2/1024}' /proc/meminfo)
CUR_SWAP=$(awk '/SwapTotal/{printf "%d", $2/1024}' /proc/meminfo)
if [ "$CUR_SWAP" -lt "$MEM_MIB" ]; then
  SIZE_GIB=$(( (MEM_MIB + 1023) / 1024 ))
  echo "  swap: ${CUR_SWAP} MiB -> ${SIZE_GIB} GiB (RAM ${MEM_MIB} MiB)"
  swapoff "$SWAPFILE" 2>/dev/null || true
  rm -f "$SWAPFILE"
  fallocate -l "${SIZE_GIB}G" "$SWAPFILE" 2>/dev/null || \
    dd if=/dev/zero of="$SWAPFILE" bs=1M count=$((SIZE_GIB*1024)) status=none
  chmod 600 "$SWAPFILE"
  if ! mkswap "$SWAPFILE" >/dev/null 2>&1; then
    dd if=/dev/zero of="$SWAPFILE" bs=1M count=$((SIZE_GIB*1024)) status=none
    chmod 600 "$SWAPFILE"; mkswap "$SWAPFILE" >/dev/null
  fi
  swapon "$SWAPFILE"
  grep -qE "^${SWAPFILE}[[:space:]]" /etc/fstab || \
    printf '%s none swap sw 0 0\n' "$SWAPFILE" >> /etc/fstab
else
  echo "  swap: already ${CUR_SWAP} MiB >= RAM ${MEM_MIB} MiB"
fi

################################################################ 2. ssh password auth
LOG_MARK "2/3 SSH password authentication"
# sshd takes the FIRST value it sees, and the cloud image ships
# 60-cloudimg-settings.conf with "PasswordAuthentication no", so the override
# must sort BEFORE it. A 99- file would be silently ineffective.
cat > /etc/ssh/sshd_config.d/00-nostromo-devbox.conf <<'EOF'
PasswordAuthentication yes
KbdInteractiveAuthentication yes
PubkeyAuthentication yes
EOF
chmod 644 /etc/ssh/sshd_config.d/00-nostromo-devbox.conf
[ -f /etc/ssh/sshd_config.d/60-cloudimg-settings.conf ] && \
  sed -i 's/^[[:space:]]*PasswordAuthentication[[:space:]]\+no/#&/' \
    /etc/ssh/sshd_config.d/60-cloudimg-settings.conf
sshd -t && systemctl restart ssh
echo "  effective: $(sshd -T 2>/dev/null | grep -E '^passwordauthentication')"

################################################################ 3. GNOME + Remote Login
LOG_MARK "3/3 GNOME desktop + GNOME Remote Desktop (Remote Login)"
apt-get "${APT_OPTS[@]}" install ubuntu-desktop-minimal gnome-remote-desktop \
  xdg-desktop-portal xdg-desktop-portal-gnome
systemctl set-default graphical.target

# Installing the desktop pulls in NetworkManager, which then runs alongside
# systemd-networkd. netplan's cloud-init DNS targets networkd, so on the next
# boot resolved ends up with NO DNS bound to the link: the box can still ping
# 1.1.1.1 but cannot resolve a name, and apt fails with "Temporary failure
# resolving archive.ubuntu.com". Pin DNS at the resolved layer, which works
# whichever daemon owns the link.
mkdir -p /etc/systemd/resolved.conf.d
printf '[Resolve]\nDNS=1.1.1.1 1.0.0.1\nFallbackDNS=8.8.8.8 8.8.4.4\n' \
  > /etc/systemd/resolved.conf.d/99-nostromo-dns.conf
systemctl restart systemd-resolved || true
getent hosts archive.ubuntu.com >/dev/null 2>&1 && echo "  DNS: OK" || echo "  DNS: WARN - not resolving"

echo "  gnome-shell          : $(dpkg-query -W -f='${Version}' gnome-shell 2>/dev/null)"
echo "  gnome-remote-desktop : $(dpkg-query -W -f='${Version}' gnome-remote-desktop 2>/dev/null)"
echo "  gdm3                 : $(dpkg-query -W -f='${Version}' gdm3 2>/dev/null)"

# Remote Login = the SYSTEM daemon. GNOME 47+ (and the Ubuntu 24.04 backport in
# grd 46.3-0ubuntu1.2 / gdm3 46.2-1ubuntu1~24.04.6) keeps the session alive
# across disconnects, so you reconnect to your running apps. Credentials live in
# a system keyfile, NOT the user's keyring -- so no session, no autologin and no
# keyring unlock is needed to configure it.
install -d -m 0755 /etc/gnome-remote-desktop
if [ ! -s /etc/gnome-remote-desktop/rdp-tls.crt ]; then
  openssl req -new -newkey rsa:4096 -days 3650 -nodes -x509 \
    -subj "/C=AU/ST=NA/L=NA/O=NOSTROMO/CN=$(hostname -s)" \
    -out /etc/gnome-remote-desktop/rdp-tls.crt \
    -keyout /etc/gnome-remote-desktop/rdp-tls.key 2>/dev/null
fi
chown -R gnome-remote-desktop:gnome-remote-desktop /etc/gnome-remote-desktop 2>/dev/null || true
chmod 600 /etc/gnome-remote-desktop/rdp-tls.key

[ -f "$PASSFILE" ] || { echo "ERROR: $PASSFILE missing - cannot set RDP credentials"; exit 1; }
RDPPASS="$(cat "$PASSFILE")"
[ -n "$RDPPASS" ] || { echo "ERROR: $PASSFILE is EMPTY"; exit 1; }

grdctl --system rdp set-tls-key  /etc/gnome-remote-desktop/rdp-tls.key
grdctl --system rdp set-tls-cert /etc/gnome-remote-desktop/rdp-tls.crt
grdctl --system rdp set-credentials "$DEVUSER" "$RDPPASS" 2>/dev/null \
  || printf '%s\n%s\n' "$DEVUSER" "$RDPPASS" | grdctl --system rdp set-credentials
grdctl --system rdp disable-view-only
grdctl --system rdp enable
systemctl enable --now gnome-remote-desktop.service

# --- DRI access -------------------------------------------------------------
# virtio-gpu exposes /dev/dri/card0 (group video) and renderD128 (group render).
# logind ACLs only cover the seat user, so the grd system daemon (running as
# user gnome-remote-desktop) gets "failed to open /dev/dri/card0: Permission
# denied" -> "failed to create dri2 screen" -> the session never starts and RDP
# shows a BLACK SCREEN after a successful login. Group membership fixes it
# (measured: 32 EGL errors -> 5, none of them permission errors).
getent group render >/dev/null || groupadd -r render
getent group video  >/dev/null || groupadd -r video
for u in gnome-remote-desktop gdm "$DEVUSER"; do
  usermod -aG render,video "$u" 2>/dev/null || true
done
cat > /etc/udev/rules.d/99-nostromo-dri.rules <<'EOF'
SUBSYSTEM=="drm", KERNEL=="renderD*", GROUP="render", MODE="0660"
SUBSYSTEM=="drm", KERNEL=="card*",    GROUP="video",  MODE="0660"
EOF

# --- stop the first-run wizard looping a polkit prompt -----------------------
# Ubuntu's first-run wizard asks to change crash-reporting ("privacy settings"),
# which needs polkit action com.ubuntu.whoopsiepreferences.change. In a remote
# session the dialog cannot authenticate and re-prompts forever.
systemctl disable --now whoopsie.service 2>/dev/null || true
echo "report_crashes=false" > /etc/default/whoopsie 2>/dev/null || true
install -d -m 0755 /etc/skel/.config
echo yes > /etc/skel/.config/gnome-initial-setup-done
USER_HOME="$(getent passwd "$DEVUSER" | cut -d: -f6)"
install -d -o "$DEVUSER" -g "$DEVUSER" -m 0755 "$USER_HOME/.config"
echo yes > "$USER_HOME/.config/gnome-initial-setup-done"
chown "$DEVUSER":"$DEVUSER" "$USER_HOME/.config/gnome-initial-setup-done"
install -d -m 0700 /etc/polkit-1/rules.d
cat > /etc/polkit-1/rules.d/49-nostromo-devbox.rules <<'EOF'
// Dev box: never interrupt a remote GNOME session with a repeating polkit
// prompt for crash-reporting/privacy prefs. sudo users already have the right.
polkit.addRule(function(action, subject) {
    if (action.id == "com.ubuntu.whoopsiepreferences.change" &&
        subject.isInGroup("sudo")) {
        return polkit.Result.YES;
    }
});
EOF
systemctl restart polkit 2>/dev/null || true

echo
echo "--- grdctl --system status ---"
grdctl --system status 2>/dev/null | grep -vE "TLS (fingerprint|certificate|key)" | sed 's/^/  /'
echo
echo "PHASE 1 COMPLETE - reboot, then TEST RDP before running provision-tools.sh"
