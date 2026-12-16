#!/usr/bin/env bash
if [ "${NOSTROMO_LIVE_OPT_IN:-}" != "1" ]; then
  printf "%s\n" 'This helper can affect a running system. Review it in an isolated test account before setting NOSTROMO_LIVE_OPT_IN=1.' >&2
  return 78 2>/dev/null || exit 78
fi

# Self-test for the wrapper's one-shot "continue" marker (Captain, 16 Dec 2026). No network: a fake ssh
# on PATH records the command the wrapper would have sent to the VM.
#
#   bash tools/nostromo-remote/test/continue-test.sh
#
# Ends with "continue-test: PASS (<n> checks)" and exit 0, or "continue-test: FAIL" and exit 1.
set -u
NR=$(cd -- "$(dirname -- "$(readlink -f -- "${BASH_SOURCE[0]}")")/.." && pwd)
WRAP=$NR/bin/claude
T=$(mktemp -d) || exit 1
trap 'rm -rf "$T"' EXIT
mkdir -p "$T/bin" "$T/lane-a" "$T/marks"
cat >"$T/bin/ssh" <<'EOF'
#!/usr/bin/env bash
printf '%s\n' "${@: -1}" >"$FAKE_SSH_OUT"
EOF
chmod +x "$T/bin/ssh"
printf '%s developer@vm.invalid /srv/lane-a\n' "$T/lane-a" >"$T/map.conf"

checks=0 fails=0
run() { # run <marker: yes|no> <args...>; leaves the sent command in $T/sent
  local mark=$1; shift
  rm -f "$T/sent" "$T/marks/lane-a"
  [[ $mark == yes ]] && : >"$T/marks/lane-a"
  ( cd "$T/lane-a" && PATH="$T/bin:$PATH" FAKE_SSH_OUT="$T/sent" NOSTROMO_REMOTE_MAP="$T/map.conf" \
      NOSTROMO_REMOTE_HOSTS=/dev/null NOSTROMO_REMOTE_LOG="$T/log" NOSTROMO_REMOTE_CONTINUE_DIR="$T/marks" \
      "$WRAP" "$@" </dev/null >/dev/null 2>&1 )
}
sent_has() { grep -q -- "nr_cmd=(claude.* --continue" "$T/sent" 2>/dev/null; }
expect() { # expect <name> <0|1 wanted from the test that follows>
  local name=$1 want=$2; shift 2
  "$@"; local got=$?
  checks=$((checks + 1))
  if [[ $got == "$want" ]]; then echo "ok   $name"; else echo "BAD  $name"; fails=$((fails + 1)); fi
}

run yes -p --input-format stream-json
expect "marker and a headless start: --continue is added" 0 sent_has
expect "the marker is removed after one use" 1 test -e "$T/marks/lane-a"
expect "the log line says remote+continue" 0 grep -q '^[^ ]* remote+continue ' "$T/log"

run no -p --input-format stream-json
expect "no marker: nothing is added" 1 sent_has

run yes -p --resume 1234 --input-format stream-json
expect "marker, but the start already names a conversation: nothing is added" 1 sent_has
expect "that marker is removed as well" 1 test -e "$T/marks/lane-a"

run yes --version
expect "marker, but not a headless start: nothing is added" 1 sent_has

if (( fails == 0 && checks == 7 )); then echo "continue-test: PASS ($checks checks)"; exit 0; fi
echo "continue-test: FAIL ($fails of $checks checks)"; exit 1
