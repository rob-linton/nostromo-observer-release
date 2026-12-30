#!/usr/bin/env bash
if [ "${NOSTROMO_LIVE_OPT_IN:-}" != "1" ]; then
  printf "%s\n" 'This helper can affect a running system. Review it in an isolated test account before setting NOSTROMO_LIVE_OPT_IN=1.' >&2
  return 78 2>/dev/null || exit 78
fi

# nostromo-rerun-manifest-gates.sh <manifest.tsv> <mode>
#
# Run every row of a repo-local gate manifest (sampleproject's scripts/local-gates.tsv, schema v2)
# whose mode column equals <mode>, from the current directory (the tree the claim is about).
# Meant to be the command an XO re-run receipt wraps, e.g.
#   bin/nostromo-rerun-receipt.sh --claim-ref sampleproject#8153 --by xo --claimed-by lane \
#     --claimed-cmd 'scripts/local-gates.tsv kernel' --tree <worktree at the merge> -- \
#     bash /abs/bin/nostromo-rerun-manifest-gates.sh scripts/local-gates.tsv kernel
# so a PR's "kernel 5/5 PASS" is re-run as the whole kernel set, not one gate of it
# (adversary panel wf_3da23902-b94 K0). Prints one line per gate and a final
# "<mode> <passed>/<total> pass|FAIL"; exits 1 if any gate failed, 2 if no row matched.
set -uo pipefail
manifest=${1:?usage: $0 <manifest.tsv> <mode>}
mode=${2:?usage: $0 <manifest.tsv> <mode>}
[ -f "$manifest" ] || { echo "no manifest at $manifest" >&2; exit 2; }
log=$(mktemp "${TMPDIR:-/tmp}/nostromo-manifest-gate.XXXXXXXX") || exit 1
trap 'rm -f -- "$log"' EXIT
total=0; passed=0
while IFS=$'\t' read -r script m _when args _reason; do
    case "$script" in ''|'#'*) continue ;; esac
    [ "$m" = "$mode" ] || continue
    total=$((total + 1))
    set -- ; [ "${args:--}" != "-" ] && read -r -a extra <<<"$args" && set -- "${extra[@]}"
    case "$script" in
        *.py) runner=(python3 "$script") ;;
        *)    runner=(bash "$script") ;;
    esac
    if "${runner[@]}" "$@" >"$log" 2>&1; then
        passed=$((passed + 1)); echo "  PASS $script"
    else
        rc=$?; echo "  FAIL $script (rc $rc)"; tail -5 "$log" | sed 's/^/      /'
    fi
done <"$manifest"
if [ "$total" -eq 0 ]; then echo "$mode 0/0: no '$mode' rows in $manifest"; exit 2; fi
if [ "$passed" -eq "$total" ]; then echo "$mode $passed/$total pass"; exit 0; fi
echo "$mode $passed/$total FAIL"; exit 1
