#!/usr/bin/env bash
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
    if "${runner[@]}" "$@" >/tmp/nostromo-manifest-gate.$$ 2>&1; then
        passed=$((passed + 1)); echo "  PASS $script"
    else
        rc=$?; echo "  FAIL $script (rc $rc)"; tail -5 /tmp/nostromo-manifest-gate.$$ | sed 's/^/      /'
    fi
done <"$manifest"
rm -f /tmp/nostromo-manifest-gate.$$
if [ "$total" -eq 0 ]; then echo "$mode 0/0: no '$mode' rows in $manifest"; exit 2; fi
if [ "$passed" -eq "$total" ]; then echo "$mode $passed/$total pass"; exit 0; fi
echo "$mode $passed/$total FAIL"; exit 1
