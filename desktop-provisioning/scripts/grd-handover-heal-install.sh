#!/bin/bash
if [ "${NOSTROMO_LIVE_OPT_IN:-}" != "1" ]; then
  printf "%s\n" 'This helper can affect a running system. Review it in an isolated test account before setting NOSTROMO_LIVE_OPT_IN=1.' >&2
  return 78 2>/dev/null || exit 78
fi

# Install grd-handover-heal on a devbox VM as a root systemd service. Idempotent:
# re-running it replaces the script and restarts the service. Run as root inside
# the VM, from a directory that also holds grd-handover-heal.sh.
#
# Why the service exists: see the header of grd-handover-heal.sh.
set -euo pipefail
here=$(cd "$(dirname "$0")" && pwd)
[ "$(id -u)" = 0 ] || { echo "run as root" >&2; exit 1; }
[ -f "$here/grd-handover-heal.sh" ] || { echo "grd-handover-heal.sh not found next to $0" >&2; exit 1; }
bash -n "$here/grd-handover-heal.sh"

install -m 0755 "$here/grd-handover-heal.sh" /usr/local/sbin/grd-handover-heal
cat > /etc/systemd/system/grd-handover-heal.service <<'UNIT'
[Unit]
Description=Let RDP logins reach running GNOME remote sessions after gnome-remote-desktop restarts
After=gnome-remote-desktop.service

[Service]
ExecStart=/usr/local/sbin/grd-handover-heal
Restart=always
RestartSec=5

[Install]
WantedBy=multi-user.target
UNIT
systemctl daemon-reload
systemctl enable grd-handover-heal.service >/dev/null 2>&1
systemctl restart grd-handover-heal.service
sleep 1
echo "grd-handover-heal: $(systemctl is-enabled grd-handover-heal.service) / $(systemctl is-active grd-handover-heal.service)"
