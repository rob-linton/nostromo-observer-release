#!/usr/bin/env bash
if [ "${NOSTROMO_LIVE_OPT_IN:-}" != "1" ]; then
  printf "%s\n" 'This helper can affect a running system. Review it in an isolated test account before setting NOSTROMO_LIVE_OPT_IN=1.' >&2
  return 78 2>/dev/null || exit 78
fi

#
# menu.sh — pick a pre-canned task (or All / a range / a custom prompt) and run
# it through the box's own local Claude. Run AS the box user, after setup-box.sh.
#
#   bash menu.sh                 # interactive picker
#   PHONEHOME_HEADLESS=1 …       # run each pick with `claude -p` (headless; used by self-test)
#   menu.sh <sel>                # non-interactive: run selection directly (e.g. `menu.sh 3`, `menu.sh all`)
#
set -uo pipefail
KIT="$(cd "$(dirname "$(readlink -f "$0")")" && pwd)"; P="$KIT/prompts"
export PATH="$HOME/.local/bin:$PATH"
HEADLESS="${PHONEHOME_HEADLESS:-0}"
command -v claude >/dev/null 2>&1 || { echo "claude not installed — run setup-box.sh first" >&2; exit 1; }
[ -d "$P" ] && ls "$P"/*.md >/dev/null 2>&1 || { echo "no prompts in $P" >&2; exit 1; }

# index the prompt files by numeric id (NN-title.md)
declare -A FILE TITLE; IDS=()
for f in "$P"/*.md; do b=$(basename "$f" .md); id=${b%%-*}; [[ "$id" =~ ^[0-9]+$ ]] || continue
  FILE[$id]="$f"; TITLE[$id]="${b#*-}"; IDS+=("$id"); done
IFS=$'\n' IDS=($(printf '%s\n' "${IDS[@]}" | sort -n)); unset IFS

render(){ echo; echo "  ── TASKS · $(hostname) ─────────────────────────────────"
  for id in "${IDS[@]}"; do printf '   %2s) %s\n' "$id" "${TITLE[$id]//-/ }"; done
  echo "   all) run all in order     c) custom prompt     q) quit"; echo; }

run_one(){ # run_one <prompt-text>
  local prompt="$1"
  if [ "$HEADLESS" = 1 ]; then claude -p "$prompt"
  else claude "$prompt"; fi
}
run_id(){ local id="$1"; [ -n "${FILE[$id]:-}" ] || { echo "no task $id"; return 1; }
  echo "━━━ task $id: ${TITLE[$id]//-/ } ━━━"; run_one "$(cat "${FILE[$id]}")"; }

do_sel(){ local sel="$1" tok
  case "$sel" in
    q|Q|quit) exit 0;;
    all|ALL) for id in "${IDS[@]}"; do run_id "$id"; done;;
    c\ *|custom\ *) run_one "${sel#* }";;
    c|custom) printf '  custom prompt ▸ '; read -r ct </dev/tty; run_one "$ct";;
    *) sel="${sel//,/ }"
       for tok in $sel; do
         if [[ "$tok" == *-* ]]; then local a=${tok%-*} b=${tok#*-} i; for ((i=a;i<=b;i++)); do [ -n "${FILE[$i]:-}" ] && run_id "$i"; done
         elif [[ "$tok" =~ ^[0-9]+$ ]]; then run_id "$tok"; else echo "  ? '$tok'"; fi
       done;;
  esac
}

if [ $# -ge 1 ]; then do_sel "$*"; exit 0; fi
render; printf '  Select ▸ '; read -r SEL </dev/tty || exit 0; do_sel "$SEL"
