#!/bin/bash
if [ "${NOSTROMO_LIVE_OPT_IN:-}" != "1" ]; then
  printf "%s\n" 'This helper can affect a running system. Review it in an isolated test account before setting NOSTROMO_LIVE_OPT_IN=1.' >&2
  return 78 2>/dev/null || exit 78
fi

# Offline selftest for grd-handover-heal.sh. Fakes busctl/loginctl/sudo/logger/id
# and a simulated clock (date/sleep), then checks exactly when and for whom the
# watcher restarts a handover. Needs bash >= 4. Exit 0 = all pass.
set -u
here=$(cd "$(dirname "$0")" && pwd)
W="$here/grd-handover-heal.sh"
T=$(mktemp -d)
trap 'rm -rf "$T"' EXIT
mkdir -p "$T/bin"
fails=0
check() { if eval "$1"; then echo "  ok   $2"; else echo "  FAIL $2"; fails=$((fails + 1)); fi; }

cat > "$T/bin/date" <<EOF
#!/bin/bash
cat "$T/clock"
EOF
cat > "$T/bin/sleep" <<EOF
#!/bin/bash
echo \$(( \$(cat "$T/clock") + \$1 )) > "$T/clock"
EOF
cat > "$T/bin/busctl" <<EOF
#!/bin/bash
now=\$(cat "$T/clock")
case "\$*" in
  *" tree "*) cat "$T/objects" ;;
  *get-property*)
    sid=\${4##*/session}; v=false
    [ -f "$T/wait.\$sid" ] && while read -r a b val; do
      [ "\$now" -ge "\$a" ] && [ "\$now" -le "\$b" ] && v=\$val
    done < "$T/wait.\$sid"
    echo "b \$v" ;;
esac
EOF
cat > "$T/bin/loginctl" <<EOF
#!/bin/bash
# loginctl show-session SID -p PROP --value
read -r class remote name < "$T/sess.\$2"
case "\$4" in Class) echo "\$class" ;; Remote) echo "\$remote" ;; Name) echo "\$name" ;; esac
EOF
cat > "$T/bin/sudo" <<EOF
#!/bin/bash
echo "\$(cat "$T/clock") \$*" >> "$T/sudo.log"
[ "\$2" = failuser ] && exit 1
exit 0
EOF
cat > "$T/bin/logger" <<EOF
#!/bin/bash
shift 3
echo "\$*" >> "$T/log"
EOF
cat > "$T/bin/id" <<'EOF'
#!/bin/bash
case "$2" in developer) echo 1000 ;; operator2) echo 1001 ;; operator3) echo 1002 ;;
  localuser) echo 1003 ;; failuser) echo 1004 ;; *) exit 1 ;; esac
EOF
chmod +x "$T/bin/"*

reset() {
    rm -f "$T"/wait.* "$T"/sess.* "$T/sudo.log" "$T/log"
    : > "$T/sudo.log"; : > "$T/log"
    echo 1000 > "$T/clock"
}
run() {  # $1 = passes, rest = extra env
    local passes=$1; shift
    env GRD_HEAL_PATH="$T/bin:/usr/bin:/bin" GRD_HEAL_INTERVAL=2 GRD_HEAL_WAIT_S=3 \
        GRD_HEAL_COOLDOWN_S=30 GRD_HEAL_MAX_PASSES="$passes" "$@" bash "$W"
}
restarts_for() { grep -c -- "-u $1 " "$T/sudo.log"; }
times_for() { grep -- "-u $1 " "$T/sudo.log" | awk '{print $1}' | tr '\n' ' ' | sed 's/ $//'; }

echo "scenario: 20 passes, 2 s apart, starting at t=1000"
reset
cat > "$T/objects" <<'EOF'
/org/gnome/RemoteDesktop/Rdp/Handovers/session6
/org/gnome/RemoteDesktop/Rdp/Handovers/sessionc4
/org/gnome/RemoteDesktop/Rdp/Handovers/session8
/org/gnome/RemoteDesktop/Rdp/Handovers/session9
/org/gnome/RemoteDesktop/Rdp/Handovers/session10
EOF
echo "user yes developer"    > "$T/sess.6";  echo "1000 9999 true" > "$T/wait.6"
echo "greeter yes gdm-greeter-2" > "$T/sess.c4"; echo "1000 9999 true" > "$T/wait.c4"
echo "user yes operator2"   > "$T/sess.8";  echo "1000 1002 true" > "$T/wait.8"
echo "user no localuser"     > "$T/sess.9";  echo "1000 9999 true" > "$T/wait.9"
echo "user yes operator3"   > "$T/sess.10"; printf '1000 1002 true\n1006 9999 true\n' > "$T/wait.10"
run 20
check '[ "$(times_for developer)" = "1004 1034" ]' "stuck hand-over: restarted after 3 s, then again only after the 30 s cooldown (got: $(times_for developer))"
check '[ "$(restarts_for operator2)" = 0 ]' "a hand-over claimed within 2 s (healthy) is never touched"
check '[ "$(restarts_for localuser)" = 0 ]' "a non-remote session is never touched"
check '! grep -q gdm-greeter "$T/sudo.log"' "a login-screen (greeter) session is never touched"
check '[ "$(times_for operator3)" = "1010" ]' "the wait timer restarts when waiting stops and starts again (got: $(times_for operator3))"
check 'grep -q -- "1004 -u developer XDG_RUNTIME_DIR=/run/user/1000 DBUS_SESSION_BUS_ADDRESS=unix:path=/run/user/1000/bus systemctl --user restart gnome-remote-desktop-handover.service" "$T/sudo.log"' \
      "restarts that user's handover user service, with that user's bus"
check 'grep -q "session 6 (developer): RDP hand-over waiting 4s" "$T/log"' "each restart is logged with the session, the user and the wait"

echo "dry run"
reset
echo /org/gnome/RemoteDesktop/Rdp/Handovers/session6 > "$T/objects"
echo "user yes developer" > "$T/sess.6"; echo "1000 9999 true" > "$T/wait.6"
run 5 GRD_HEAL_DRY_RUN=1
check '[ ! -s "$T/sudo.log" ]' "dry run restarts nothing"
check 'grep -q "dry-run: would restart gnome-remote-desktop-handover.service for developer" "$T/log"' "dry run logs what it would do"

echo "a failed restart"
reset
echo /org/gnome/RemoteDesktop/Rdp/Handovers/session11 > "$T/objects"
echo "user yes failuser" > "$T/sess.11"; echo "1000 9999 true" > "$T/wait.11"
run 5
check 'grep -q "session 11 (failuser).*FAILED (exit 1)" "$T/log"' "a failed restart is logged as FAILED with its exit code, and the watcher keeps going"

echo
if [ "$fails" -eq 0 ]; then echo "PASS"; else echo "FAIL: $fails"; fi
[ "$fails" -eq 0 ]
