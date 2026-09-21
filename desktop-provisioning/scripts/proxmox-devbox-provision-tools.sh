#!/usr/bin/env bash
if [ "${NOSTROMO_LIVE_OPT_IN:-}" != "1" ]; then
  printf "%s\n" 'This helper can affect a running system. Review it in an isolated test account before setting NOSTROMO_LIVE_OPT_IN=1.' >&2
  return 78 2>/dev/null || exit 78
fi

# PHASE 2 of 2 - developer toolchains. Run only AFTER provision-desktop.sh and
# after RDP has been tested working.
#   sudo DEVUSER=developer ./provision-tools.sh
set -euo pipefail

DEVUSER="${DEVUSER:-developer}"
PASSFILE="${PASSFILE:-/root/.devpass}"
FLUTTER_DIR="${FLUTTER_DIR:-/opt/flutter}"
LOG_MARK(){ echo; echo "########## $* ##########"; }

export DEBIAN_FRONTEND=noninteractive
export NEEDRESTART_MODE=a
export NEEDRESTART_SUSPEND=1
APT_OPTS=(-y -o Dpkg::Options::=--force-confdef -o Dpkg::Options::=--force-confold)

id "$DEVUSER" >/dev/null 2>&1 || { echo "ERROR: user $DEVUSER missing"; exit 1; }
USER_HOME="$(getent passwd "$DEVUSER" | cut -d: -f6)"

as_dev(){ sudo -u "$DEVUSER" -H bash -lc "$*"; }

################################################################ 4. VS Code
LOG_MARK "1/6 Visual Studio Code + Ghostty terminal"
apt-get "${APT_OPTS[@]}" install ghostty || echo "  WARN: ghostty not available"
install -d -m 0755 /usr/share/keyrings
wget -qO- https://packages.microsoft.com/keys/microsoft.asc \
  | gpg --dearmor > /usr/share/keyrings/microsoft.gpg
chmod 644 /usr/share/keyrings/microsoft.gpg
cat > /etc/apt/sources.list.d/vscode.list <<'EOF'
deb [arch=amd64 signed-by=/usr/share/keyrings/microsoft.gpg] https://packages.microsoft.com/repos/code stable main
EOF
apt-get update
apt-get "${APT_OPTS[@]}" install code

################################################################ 5. Node + Claude Code
LOG_MARK "2/6 Node.js + Claude Code"
if ! command -v node >/dev/null 2>&1 || [ "$(node -v 2>/dev/null | sed 's/v\([0-9]*\).*/\1/')" -lt 20 ] 2>/dev/null; then
  curl -fsSL https://deb.nodesource.com/setup_22.x | bash -
  apt-get "${APT_OPTS[@]}" install nodejs
fi
# native installer first, npm as fallback
if ! as_dev 'curl -fsSL https://claude.ai/install.sh | bash' ; then
  echo "native installer failed; falling back to npm"
  npm install -g @anthropic-ai/claude-code
fi

################################################################ 6. Flutter + Dart
LOG_MARK "3/6 Flutter + Dart toolchain"
apt-get "${APT_OPTS[@]}" install clang cmake ninja-build libgtk-3-dev liblzma-dev
if [ ! -x "$FLUTTER_DIR/bin/flutter" ]; then
  FURL=$(curl -fsSL https://storage.googleapis.com/flutter_infra_release/releases/releases_linux.json \
    | jq -r '.base_url as $b | .current_release.stable as $h | (.releases[] | select(.hash==$h) | "\($b)/\(.archive)")')
  [ -n "$FURL" ] || { echo "ERROR: could not resolve Flutter stable URL"; exit 1; }
  echo "flutter tarball: $FURL"
  curl -fL --retry 3 -o /tmp/flutter.tar.xz "$FURL"
  rm -rf "$FLUTTER_DIR"
  mkdir -p "$(dirname "$FLUTTER_DIR")"
  tar -xJf /tmp/flutter.tar.xz -C "$(dirname "$FLUTTER_DIR")"
  rm -f /tmp/flutter.tar.xz
fi
chown -R "$DEVUSER":"$DEVUSER" "$FLUTTER_DIR"
cat > /etc/profile.d/99-flutter.sh <<EOF
export PATH="\$PATH:${FLUTTER_DIR}/bin:${FLUTTER_DIR}/bin/cache/dart-sdk/bin"
EOF
chmod 644 /etc/profile.d/99-flutter.sh
as_dev "git config --global --add safe.directory ${FLUTTER_DIR} || true"
as_dev "${FLUTTER_DIR}/bin/flutter --disable-analytics >/dev/null 2>&1 || true"
as_dev "${FLUTTER_DIR}/bin/flutter precache --linux >/dev/null 2>&1 || true"

################################################################ 7. Rust + clippy
LOG_MARK "4/6 Rust toolchain + clippy"
# NB: rustup-init's --component takes ONE value; a second is parsed as a
# positional and the installer exits with a usage error. Add components after.
as_dev 'curl --proto "=https" --tlsv1.2 -sSf https://sh.rustup.rs | sh -s -- -y --no-modify-path --default-toolchain stable --profile default'
as_dev '"$HOME"/.cargo/bin/rustup component add clippy rustfmt'
cat > /etc/profile.d/99-rust.sh <<'EOF'
export PATH="$PATH:$HOME/.cargo/bin"
EOF
chmod 644 /etc/profile.d/99-rust.sh

################################################################ 8. screen capture
LOG_MARK "5/6 screen capture tooling"
apt-get "${APT_OPTS[@]}" install gnome-screenshot imagemagick scrot xdotool x11-utils \
  grim slurp wl-clipboard xclip
cat > /usr/local/bin/grab-area <<'EOF'
#!/usr/bin/env bash
# Capture a rectangular AREA of the screen to a file.
#   grab-area <x> <y> <w> <h> <outfile.png>   # scripted, fixed region
#   grab-area -i <outfile.png>                # interactive: drag to select
# Picks a backend for the live session (GNOME/Wayland or X11).
set -euo pipefail
usage(){ sed -n '2,6p' "$0"; exit 2; }
[ $# -ge 2 ] || usage

if [ "${1:-}" = "-i" ]; then
  OUT="$2"
  if [ "${XDG_SESSION_TYPE:-}" = "wayland" ] || [ -n "${WAYLAND_DISPLAY:-}" ]; then
    if command -v gnome-screenshot >/dev/null; then exec gnome-screenshot -a -f "$OUT"; fi
    if command -v slurp >/dev/null && command -v grim >/dev/null; then exec grim -g "$(slurp)" "$OUT"; fi
  fi
  if command -v scrot >/dev/null; then exec scrot -s -o "$OUT"; fi
  if command -v import >/dev/null; then exec import "$OUT"; fi
  echo "no interactive backend available" >&2; exit 1
fi

[ $# -eq 5 ] || usage
X="$1"; Y="$2"; W="$3"; H="$4"; OUT="$5"

# 1) GNOME Shell D-Bus (works on GNOME Wayland, incl. a gnome-remote-desktop session)
if gdbus call --session --dest org.gnome.Shell.Screenshot \
     --object-path /org/gnome/Shell/Screenshot \
     --method org.gnome.Shell.Screenshot.ScreenshotArea \
     "$X" "$Y" "$W" "$H" false "$OUT" >/dev/null 2>&1; then
  [ -s "$OUT" ] && { echo "$OUT"; exit 0; }
fi
# 2) wlroots-style Wayland
if command -v grim >/dev/null && grim -g "${X},${Y} ${W}x${H}" "$OUT" 2>/dev/null; then
  [ -s "$OUT" ] && { echo "$OUT"; exit 0; }
fi
# 3) X11
if command -v import >/dev/null && import -window root -crop "${W}x${H}+${X}+${Y}" +repage "$OUT" 2>/dev/null; then
  [ -s "$OUT" ] && { echo "$OUT"; exit 0; }
fi
if command -v scrot >/dev/null && scrot -a "${X},${Y},${W},${H}" -o "$OUT" 2>/dev/null; then
  [ -s "$OUT" ] && { echo "$OUT"; exit 0; }
fi
echo "grab-area: no working backend for this session" >&2
exit 1
EOF
chmod 755 /usr/local/bin/grab-area

################################################################ 9. done
################################################################ 6. PATH
LOG_MARK "6/6 put the toolchains on PATH for EVERY shell"
# /etc/profile.d is read only by LOGIN shells. A terminal started inside the
# GNOME session (ghostty, gnome-terminal) is a NON-login shell, so it would not
# see claude, flutter, dart or cargo -- `claude: command not found` in the
# desktop even though `ssh ... bash -lc claude` works. Verifying with a login
# shell HIDES this; test with `bash -c`. /usr/local/bin is on the default PATH
# for every shell type, so symlink the user-facing commands there.
link(){ [ -e "$1" ] && ln -sfn "$1" "/usr/local/bin/$2" && echo "  $2"; }
link "$USER_HOME/.local/bin/claude"                claude
link /opt/flutter/bin/flutter                      flutter
link /opt/flutter/bin/cache/dart-sdk/bin/dart      dart
for b in cargo rustc rustup rustfmt cargo-clippy clippy-driver rust-analyzer; do
  link "$USER_HOME/.cargo/bin/$b" "$b"
done

cat > /etc/profile.d/99-devbox-path.sh <<'EOF'
case ":$PATH:" in *":$HOME/.local/bin:"*) ;; *) PATH="$HOME/.local/bin:$PATH";; esac
case ":$PATH:" in *":/opt/flutter/bin:"*) ;; *) PATH="$PATH:/opt/flutter/bin:/opt/flutter/bin/cache/dart-sdk/bin";; esac
case ":$PATH:" in *":$HOME/.cargo/bin:"*) ;; *) PATH="$PATH:$HOME/.cargo/bin";; esac
export PATH
EOF
chmod 644 /etc/profile.d/99-devbox-path.sh

echo "  verifying in a NON-login shell:"
for t in claude flutter dart cargo clippy-driver; do
  printf "    %-14s %s\n" "$t" "$(bash -c "command -v $t" 2>/dev/null || echo NOT-FOUND)"
done

LOG_MARK "toolchains complete"
date -Is
