#!/usr/bin/env bash
if [ "${NOSTROMO_LIVE_OPT_IN:-}" != "1" ]; then
  printf "%s\n" 'This helper can affect a running system. Review it in an isolated test account before setting NOSTROMO_LIVE_OPT_IN=1.' >&2
  return 78 2>/dev/null || exit 78
fi

# Install the nostromo-remote wrapper as ~/.local/bin/claude (atomic symlink swap).
# DRY RUN by default: prints what it would do and changes nothing. --apply acts.
#
#   bash install.sh [--apply] [--status] [--home DIR] [--skip-tests]
#
# What --apply does:
#   1. records the exact current target of ~/.local/bin/claude in install-record.conf;
#   2. writes REAL_CLAUDE=<that target, resolved to an absolute path> to real-claude.conf;
#   3. ln -s <this dir>/bin/claude to a temp name, then mv -T it over ~/.local/bin/claude;
#   4. checks `~/.local/bin/claude --version` (run from /) matches the real claude, else restores
#      the old symlink at once.
# Undo with rollback.sh. --home is for tests (a fake HOME); the real install uses $HOME.
set -u
NR=$(cd -- "$(dirname -- "$(readlink -f -- "${BASH_SOURCE[0]}")")" && pwd)
WRAP=$NR/bin/claude
apply=0 status=0 skip_tests=0 home=${HOME:-/home/reviewer}
while (( $# )); do
  case $1 in
    --apply) apply=1 ;;
    --status) status=1 ;;
    --skip-tests) skip_tests=1 ;;
    --home) home=$2; shift ;;
    *) echo "usage: install.sh [--apply] [--status] [--home DIR] [--skip-tests]" >&2; exit 2 ;;
  esac
  shift
done
LINK=$home/.local/bin/claude
die() { echo "install: $*" >&2; exit 1; }
wrap_abs=$(readlink -f -- "$WRAP")

if (( status )); then
  echo "link:      $LINK -> $(readlink -- "$LINK" 2>/dev/null || echo '(not a symlink)')"
  if [[ $(readlink -f -- "$LINK" 2>/dev/null) == "$wrap_abs" ]]; then echo "wrapper:   ACTIVE"
  else echo "wrapper:   NOT active (never installed, rolled back, or replaced by a claude auto-update)"; fi
  echo "real conf: $(cat "$NR/real-claude.conf" 2>/dev/null || echo '(none)')"
  echo "record:    $( { tr '\n' ' ' <"$NR/install-record.conf"; } 2>/dev/null || echo '(none)')"
  echo "mapped:    $(grep -cvE '^[[:space:]]*(#|$)' "$NR/remote-map.conf" 2>/dev/null) line(s) in remote-map.conf"
  echo "last log:  $(tail -1 "$NR/wrapper.log" 2>/dev/null)"
  exit 0
fi

[[ -x $WRAP ]] || die "wrapper $WRAP missing or not executable"
[[ -L $LINK ]] || die "$LINK is not a symlink; refusing (expected the claude installer's symlink)"
cur=$(readlink -- "$LINK")                  # exact target text, restored verbatim by rollback
cur_abs=$(readlink -f -- "$LINK")
if [[ $cur_abs == "$wrap_abs" ]]; then echo "install: already installed ($LINK -> $cur)"; exit 0; fi
[[ -f $cur_abs && -x $cur_abs ]] || die "$LINK -> $cur does not resolve to an executable"
sz=$(stat -L -c %s -- "$cur_abs")
if (( sz < 1048576 )) && grep -q NOSTROMO_REMOTE_WRAPPER_MARKER -- "$cur_abs"; then
  die "$cur_abs is a copy of the wrapper, not the real claude"
fi
case $cur_abs in "$home"/.local/share/claude/versions/*) ;;
  *) echo "install: note: real claude $cur_abs is outside $home/.local/share/claude/versions" ;; esac

if (( ! skip_tests )); then
  echo "install: running self-tests"
  bash "$NR/test/run-tests.sh" >"$NR/.install-tests.out" 2>&1 \
    || { tail -5 "$NR/.install-tests.out"; die "self-tests failed: see $NR/.install-tests.out"; }
  tail -1 "$NR/.install-tests.out"
fi

# Preflight: the wrapper, pointed at the real claude, gives the same --version from an unmapped dir.
want=$(cd / && "$cur_abs" --version 2>&1)
got=$(cd / && NOSTROMO_REMOTE_REAL_CLAUDE=$cur_abs NOSTROMO_REMOTE_LOG=/dev/null "$WRAP" --version 2>&1)
[[ $got == "$want" ]] || die "preflight: wrapper --version '$got' != real '$want'"

echo "install: plan"
echo "  record      $NR/install-record.conf: OLD_TARGET=$cur"
echo "  write       $NR/real-claude.conf: REAL_CLAUDE=$cur_abs"
echo "  swap        $LINK: '$cur' -> '$WRAP' (ln -s to a temp name, mv -T over the link)"
echo "  verify      $LINK --version == '$want'"
if (( ! apply )); then echo "install: DRY RUN, nothing changed. Re-run with --apply to install."; exit 0; fi

umask 022
tmpw() { local f=$1; shift; printf '%s\n' "$@" >"$f.tmp.$$" && mv -T -- "$f.tmp.$$" "$f"; }
[[ -f $NR/install-record.conf ]] && cp -p -- "$NR/install-record.conf" "$NR/install-record.conf.prev"
tmpw "$NR/install-record.conf" "OLD_TARGET=$cur" "LINK=$LINK" "INSTALLED_AT=$(date -u +%FT%TZ)" \
  || die "could not write install-record.conf"
tmpw "$NR/real-claude.conf" "REAL_CLAUDE=$cur_abs" || die "could not write real-claude.conf"

tmp=$LINK.nostromo-remote.$$
rm -f -- "$tmp"
ln -s -- "$WRAP" "$tmp" || die "ln -s failed"
mv -T -- "$tmp" "$LINK" || { rm -f -- "$tmp"; die "mv -T failed; $LINK unchanged"; }

now=$(cd / && "$LINK" --version 2>&1)
if [[ $(readlink -f -- "$LINK") != "$wrap_abs" || $now != "$want" ]]; then
  echo "install: verify FAILED (got '$now'); restoring $LINK -> $cur" >&2
  ln -s -- "$cur" "$tmp" && mv -T -- "$tmp" "$LINK"
  exit 1
fi
echo "install: DONE. $LINK -> $(readlink -- "$LINK"); --version: $now"
echo "install: undo with: bash $NR/rollback.sh --apply"
