#!/usr/bin/env bash
if [ "${NOSTROMO_LIVE_OPT_IN:-}" != "1" ]; then
  printf "%s\n" 'This helper can affect a running system. Review it in an isolated test account before setting NOSTROMO_LIVE_OPT_IN=1.' >&2
  return 78 2>/dev/null || exit 78
fi

# Undo install.sh: put ~/.local/bin/claude back to the exact symlink target recorded at install.
# DRY RUN by default. --apply acts. --force restores even if the link is no longer the wrapper
# or the recorded target no longer exists.
#
#   bash rollback.sh [--apply] [--force] [--home DIR]
set -u
NR=$(cd -- "$(dirname -- "$(readlink -f -- "${BASH_SOURCE[0]}")")" && pwd)
WRAP=$NR/bin/claude
apply=0 force=0 home=${HOME:-/home/reviewer}
while (( $# )); do
  case $1 in
    --apply) apply=1 ;;
    --force) force=1 ;;
    --home) home=$2; shift ;;
    *) echo "usage: rollback.sh [--apply] [--force] [--home DIR]" >&2; exit 2 ;;
  esac
  shift
done
LINK=$home/.local/bin/claude
REC=$NR/install-record.conf
die() { echo "rollback: $*" >&2; exit 1; }

[[ -r $REC ]] || die "no $REC: nothing was installed from here"
old='' reclink=''
while IFS= read -r line || [[ -n $line ]]; do
  case $line in OLD_TARGET=*) old=${line#OLD_TARGET=} ;; LINK=*) reclink=${line#LINK=} ;; esac
done <"$REC"
[[ -n $old ]] || die "$REC has no OLD_TARGET"
[[ -z $reclink || $reclink == "$LINK" ]] || die "record is for $reclink, not $LINK (use --home)"

cur=$(readlink -- "$LINK" 2>/dev/null)
if [[ $(readlink -f -- "$LINK" 2>/dev/null) != "$(readlink -f -- "$WRAP")" ]]; then
  echo "rollback: $LINK is not the wrapper (now -> ${cur:-?}); a claude auto-update may have replaced it."
  (( force )) || { echo "rollback: nothing to do (--force restores the recorded target anyway)"; exit 0; }
fi
# A relative target resolves against the link's folder.
case $old in /*) old_abs=$old ;; *) old_abs=$(dirname -- "$LINK")/$old ;; esac
if [[ ! -x $old_abs ]]; then
  echo "rollback: recorded target $old does not exist or is not executable (pruned by an update?)" >&2
  (( force )) || die "refusing without --force; newest version: $(ls -1 "$home/.local/share/claude/versions" 2>/dev/null | sort -V | tail -1)"
fi

echo "rollback: plan: $LINK: '${cur:-?}' -> '$old' (ln -s to a temp name, mv -T over the link)"
if (( ! apply )); then echo "rollback: DRY RUN, nothing changed. Re-run with --apply."; exit 0; fi

tmp=$LINK.nostromo-remote.$$
rm -f -- "$tmp"
ln -s -- "$old" "$tmp" || die "ln -s failed"
mv -T -- "$tmp" "$LINK" || { rm -f -- "$tmp"; die "mv -T failed; $LINK unchanged"; }
[[ $(readlink -- "$LINK") == "$old" ]] || die "verify failed: $LINK -> $(readlink -- "$LINK")"
echo "rollback: DONE. $LINK -> $(readlink -- "$LINK"); --version: $(cd / && "$LINK" --version 2>&1 | head -1)"
mv -f -- "$REC" "$REC.rolled-back"
