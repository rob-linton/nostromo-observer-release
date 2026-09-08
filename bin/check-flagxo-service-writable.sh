#!/usr/bin/env bash
if [ "${NOSTROMO_LIVE_OPT_IN:-}" != "1" ]; then
  printf "%s\n" 'This helper can affect a running system. Review it in an isolated test account before setting NOSTROMO_LIVE_OPT_IN=1.' >&2
  return 78 2>/dev/null || exit 78
fi

# check-flagxo-service-writable.sh — regression guard for the Flag XO systemd unit.
#
# THE BUG THIS CATCHES: nostromo-flagxo.service ran ProtectSystem=strict (whole FS read-only
# except ReadWritePaths) with NO ReadWritePaths, so /home/reviewer mounted READ-ONLY and every write
# — the driver's ~/nostromo-flag/reports AND the spawned `claude`'s ~/.nostromo-review-agent + ~/.claude.json —
# EROFS'd, Restart=on-failure crash-looped, and this tier (the unit is its only enable path) never
# booted. This asserts: when ProtectSystem is strict|full, ReadWritePaths must cover EVERY dir the
# flagxo login actually writes. RED-provable: delete the ReadWritePaths line and this fails.
set -uo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
UNIT="$HERE/flagbridge/systemd/nostromo-flagxo.service"
fail() { echo "FAIL: $*" >&2; exit 1; }

[ -f "$UNIT" ] || fail "unit not found: $UNIT"

# The dirs the flagxo login actually writes (ground-truthed from flagbridge/src/flagxo/mod.rs
# write_row/write_fleet_status + bin/nostromo-flagxo.rs cwd/reports, and the spawned claude's home).
# ~/.claude.json is a $HOME file, so only /home/reviewer (or an ancestor) can cover it.
REQUIRED_WRITES=(
  /home/reviewer/nostromo-flag/reports  # driver: hub-audit/, FLEET_STATUS.md, FLEET_PLAN.md
  /home/reviewer/.nostromo-review-agent                # spawned claude: creds + session state
  /home/reviewer/.claude.json           # spawned claude: top-level config ($HOME file)
)

# ProtectSystem value (last wins; strip inline comments none exist in .service values)
protect="$(grep -E '^[[:space:]]*ProtectSystem=' "$UNIT" | tail -1 | cut -d= -f2- | tr -d '[:space:]')"
[ -n "$protect" ] || { echo "SKIP: no ProtectSystem set (nothing to pair)"; exit 0; }
case "$protect" in
  strict|full) : ;;                                # these mount the FS (or /usr,/boot,/etc) read-only
  *) echo "PASS: ProtectSystem=$protect does not read-only the home; no ReadWritePaths needed"; exit 0 ;;
esac

# Collect every ReadWritePaths token (the directive may repeat; each may list several paths).
mapfile -t rwp < <(grep -E '^[[:space:]]*ReadWritePaths=' "$UNIT" | cut -d= -f2- | tr ' ' '\n' | sed '/^$/d')
[ "${#rwp[@]}" -gt 0 ] || fail "ProtectSystem=$protect but NO ReadWritePaths — the flagxo home is read-only; every write EROFS-crash-loops (the exact DoD-6 bug)"

# Every required write dir must be covered by a ReadWritePaths entry that is it OR an ancestor.
missing=()
for w in "${REQUIRED_WRITES[@]}"; do
  ok=0
  for p in "${rwp[@]}"; do
    p="${p%/}"
    # p covers w when w == p or w starts with "p/"
    if [ "$w" = "$p" ] || [ "${w#"$p"/}" != "$w" ]; then ok=1; break; fi
  done
  [ "$ok" -eq 1 ] || missing+=("$w")
done

if [ "${#missing[@]}" -gt 0 ]; then
  fail "ProtectSystem=$protect but ReadWritePaths (${rwp[*]}) does NOT cover: ${missing[*]} — those writes will EROFS. Add /home/reviewer (covers the ~/.claude.json \$HOME file too)."
fi

echo "PASS: ProtectSystem=$protect is paired with ReadWritePaths=[${rwp[*]}] covering all ${#REQUIRED_WRITES[@]} flagxo write dirs (driver reports + ~/.nostromo-review-agent + ~/.claude.json)."
exit 0
