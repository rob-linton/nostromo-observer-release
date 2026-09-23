#!/usr/bin/env bash
if [ "${NOSTROMO_LIVE_OPT_IN:-}" != "1" ]; then
  printf "%s\n" 'This helper can affect a running system. Review it in an isolated test account before setting NOSTROMO_LIVE_OPT_IN=1.' >&2
  return 78 2>/dev/null || exit 78
fi

# Create an Ubuntu 24.04 dev VM on a Proxmox node-0X box, attached to the
# VPN-routed vmbr1 bridge. Run as root ON the Proxmox host.
#
# Everything is DERIVED from the Proxmox hostname + an instance number:
#
#   PVE host      node-0X                     (hostname -s)
#   box index     X                         (trailing digits of the hostname)
#   VM name       node-0X-devN                e.g. nodee-dev1, nodee-dev2
#   VMID          9100 + (N-1)              e.g. 9100, 9101
#   IP            10.0.X.(9+N)/24           e.g. 192.0.2.73, 192.0.2.22
#   gateway       10.0.X.1                  (the vmbr1 address)
#
# Usage:  ./nodee-create-ubuntu-devbox.sh [N]
#         N omitted -> lowest instance number whose NAME, VMID and IP are all free.
set -euo pipefail

die(){ echo "ERROR: $*" >&2; exit 1; }

PVEHOST="${PVEHOST:-$(hostname -s)}"
BOXIDX="${BOXIDX:-$(printf '%s' "$PVEHOST" | sed -n 's/.*[^0-9]\([0-9]\+\)$/\1/p' | sed 's/^0*//')}"
[ -n "$BOXIDX" ] || die "cannot derive box index from hostname '$PVEHOST' (expected a trailing number, e.g. nodee)"

VMID_BASE="${VMID_BASE:-9100}"
IP_BASE="${IP_BASE:-10}"          # devN -> 10.0.X.(IP_BASE + N - 1)
SUBNET="10.0.${BOXIDX}"
GW="${GW:-${SUBNET}.1}"

# --- pick the instance number ---------------------------------------------
DEVNUM="${1:-${DEVNUM:-}}"
if [ -z "$DEVNUM" ]; then
  for n in $(seq 1 50); do
    _name="${PVEHOST}-dev${n}"; _vmid=$((VMID_BASE + n - 1)); _ip="${SUBNET}.$((IP_BASE + n - 1))"
    qm status "$_vmid" >/dev/null 2>&1 && continue
    qm list 2>/dev/null | awk '{print $2}' | grep -qx "$_name" && continue
    ping -c1 -W1 "$_ip" >/dev/null 2>&1 && continue
    DEVNUM="$n"; break
  done
  [ -n "$DEVNUM" ] || die "no free instance slot found in 1..50"
  echo "==> auto-selected instance number: $DEVNUM"
fi
case "$DEVNUM" in (''|*[!0-9]*) die "instance number must be numeric, got '$DEVNUM'";; esac

NAME="${PVEHOST}-dev${DEVNUM}"
VMID="${VMID:-$((VMID_BASE + DEVNUM - 1))}"
IPADDR="${IPADDR:-${SUBNET}.$((IP_BASE + DEVNUM - 1))}"

# --- fixed spec ------------------------------------------------------------
MEM_MB="${MEM_MB:-16384}"
# cores = 50% of the host's logical CPUs (floor, min 1)
HOSTCPUS="${HOSTCPUS:-$(nproc)}"
CORES="${CORES:-$(( (HOSTCPUS/2) < 1 ? 1 : (HOSTCPUS/2) ))}"
# 200G, not 80G: local-lvm is LVM-thin, so the disk consumes only what is
# actually written (a fresh box sits ~17 GB). Growing later is a manual
# two-step (qm disk resize + growpart/resize2fs) and shrinking is impossible,
# so oversizing is free and undersizing is the expensive mistake.
DISK_GB="${DISK_GB:-200}"
BRIDGE="${BRIDGE:-vmbr1}"
DNS="${DNS:-1.1.1.1}"
# std VGA, NOT virtio-gpu. virtio-gpu offers far larger modes (5120x2160) but
# gnome-remote-desktop cannot initialise EGL on it in this guest
# ("failed to open /dev/dri/card0: Permission denied", "failed to create dri2
# screen"), so the session never starts and RDP shows a BLACK SCREEN after a
# successful login. Measured on both 24.04 and 26.04. std VGA caps at 1920x1080
# and works.
VGA_MEM="${VGA_MEM:-64}"
CIUSER="${CIUSER:-developer}"
STORAGE="${STORAGE:-local-lvm}"
IMG="${IMG:-/var/lib/vz/template/iso/ubuntu-26.04-server-cloudimg-amd64.img}"
PASSFILE="${PASSFILE:-/root/.devpass}"
PUBKEYFILE="${PUBKEYFILE:-/root/.devbox_keys.pub}"

[ -f "$IMG" ]        || die "cloud image not found: $IMG"
[ -f "$PASSFILE" ]   || die "password file not found: $PASSFILE"
[ -f "$PUBKEYFILE" ] || die "pubkey file not found: $PUBKEYFILE"
qm status "$VMID" >/dev/null 2>&1 && die "VMID $VMID already exists"
ip -br addr show "$BRIDGE" >/dev/null 2>&1 || die "bridge $BRIDGE not present on $PVEHOST"

cat <<EOF
==> creating
    PVE host : $PVEHOST  (box index $BOXIDX)
    VM name  : $NAME
    VMID     : $VMID
    spec     : ${CORES} cores (50% of ${HOSTCPUS} host CPUs), ${MEM_MB} MB, ${DISK_GB} G
    network  : $BRIDGE  ${IPADDR}/24  gw $GW  dns $DNS
    user     : $CIUSER
EOF

qm create "$VMID" \
  --name "$NAME" --memory "$MEM_MB" --cores "$CORES" --sockets 1 \
  --cpu host --machine q35 --ostype l26 --scsihw virtio-scsi-single \
  --net0 "virtio,bridge=${BRIDGE}" --vga "std,memory=${VGA_MEM:-64}" --serial0 socket \
  --agent enabled=1 --onboot 1

echo "==> importing cloud image"
if qm disk import --help >/dev/null 2>&1; then
  qm disk import "$VMID" "$IMG" "$STORAGE"
else
  qm importdisk "$VMID" "$IMG" "$STORAGE"
fi

UNUSED=$(qm config "$VMID" | awk -F': ' '/^unused[0-9]+:/{print $2; exit}')
[ -n "$UNUSED" ] || die "could not find imported disk volume"
qm set "$VMID" --scsi0 "${UNUSED},discard=on,ssd=1"
qm set "$VMID" --boot order=scsi0
qm disk resize "$VMID" scsi0 "${DISK_GB}G"

echo "==> cloud-init (guest hostname is taken from the VM name: $NAME)"
qm set "$VMID" --ide2 "${STORAGE}:cloudinit"
qm set "$VMID" --ciuser "$CIUSER"
qm set "$VMID" --cipassword "$(cat "$PASSFILE")"
qm set "$VMID" --sshkeys "$PUBKEYFILE"
qm set "$VMID" --ipconfig0 "ip=${IPADDR}/24,gw=${GW}"
qm set "$VMID" --nameserver "$DNS"
qm set "$VMID" --ciupgrade 0

echo "==> starting"
qm start "$VMID"
echo "==> done: $NAME (VMID $VMID) at $IPADDR"
