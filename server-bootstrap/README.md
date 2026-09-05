# server-bootstrap

Portable bootstrap for standing up a **new Linux box** as a NOSTROMO server —
the human-run scripts that get a bare **Ubuntu Server** install to the point
where Claude Code can take over and reproduce the rest of the machine.

These are the files you copy onto a USB stick (ext4) and carry to the new box.
They are the *bootstrap*; the authoritative, verbatim runbook they build toward
is [`../setting-up-linux/README.md`](../setting-up-linux/README.md).

## The three files

| File | Who runs it | What it does |
|---|---|---|
| `install-desktop.sh` | **human, FIRST** (sudo) | Provisions the reference box's desktop: XFCE + **TigerVNC**, one desktop per account `operator1..9` locked to its own display/port (`:N` → `590N`), plus Google Chrome (+ the Chrome-keyring fix). A fresh Ubuntu Server has no X server and no browser, so this is what makes Claude's OAuth `/login` (and later the Flutter `term/` GUI) possible. Each user then sets their own VNC password (`vncpasswd`) and connects to `<box>:590N`. RDP/xrdp is deliberately off. |
| `install-claude.sh` | **human, SECOND** | Installs the Claude Code CLI via Anthropic's official installer and puts `~/.local/bin` on PATH. Idempotent. |
| `SETUP-SERVER.md` | **hand to Claude, AFTER `/login`** | The runbook Claude executes to reproduce the reference server: toolchains → Claude config → git/gh → Chrome fix → clone repo → NOSTROMO stack. It sequences `../setting-up-linux/README.md` and flags every human-in-the-loop step. |

## Run order on the new box

```
1. Install Ubuntu Server, boot, log in (console or SSH).
2. sudo bash install-desktop.sh     # provisions TigerVNC for operator1..9
3. developerN$ vncpasswd            # each user mints their own VNC password
   developerN$ sudo systemctl restart tigervncserver@:N
4. connect a VNC client to  <box>:590N  (operator1→5901 … operator9→5909, TLS)
5. bash install-claude.sh           # in your VNC desktop's terminal
6. source ~/.bashrc ; claude        # /login → Chrome opens for OAuth
7. claude  →  "Read SETUP-SERVER.md and carry it out."
```

The reference box (`reviewnode`) locks each VNC display/port to one account via
`/etc/tigervnc/vncserver.users` (`:N=developerN`), XFCE session, 1920×1080,
`TLSVnc,VncAuth`. VNC binds all interfaces (`$localhost="no"`) and is reached
over the box's **WireGuard VPN** — run it only behind a trusted VPN, or set
`$localhost="yes"` and SSH-tunnel `ssh -L 590N:localhost:590N <box>`.

**Why the desktop is step 1, not part of `SETUP-SERVER.md`:** Claude can't run
`SETUP-SERVER.md` until it's logged in, and login needs a browser + display — so
the desktop/browser must be installed by a human *before* Claude starts.

## Golden rule

Every login authenticates **itself** — never copy `~/.claude/.credentials.json`,
the gh token, or the broker token between logins/boxes. Mint each in place.

## Make a carrier USB (from a machine that has the repo)

ext4 keeps the scripts' executable bit; the USB is Linux-only (matches the
server-bootstrap use case). Adjust the device — **formatting erases it**.

```bash
DEV=/dev/sdX                                   # the USB disk (verify with lsblk!)
sudo wipefs -a "$DEV"
sudo parted -s "$DEV" mklabel gpt
sudo parted -s "$DEV" mkpart primary ext4 1MiB 100%
sudo mkfs.ext4 -F -L SETUP "${DEV}1"
MP=$(mktemp -d); sudo mount "${DEV}1" "$MP"
sudo cp server-bootstrap/* "$MP"/              # files land at the USB root
sudo chown -R "$(id -un):$(id -gn)" "$MP"; sync
sudo umount "$MP"; rmdir "$MP"
```
