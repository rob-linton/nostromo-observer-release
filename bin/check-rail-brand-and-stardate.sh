#!/usr/bin/env bash
# Operator 2026-09-07, with a screenshot of the rail's bottom:
#   "remove this weird circle and put the online - 1/1 in the left bottom corner in the orange
#    panel. also remove the stardate reference"
#
# Three separate removals/moves, so three separate clauses — a single grep would let two of them
# regress silently while the third kept the check green.
set -uo pipefail
R="$(cd "$(dirname "$0")/.." && pwd)"
H="$R/flagbridge/viewer/index.html"; J="$R/flagbridge/viewer/assets/app.js"
for f in "$H" "$J"; do [ -r "$f" ] || { echo "CHECK_BROKEN: cannot read $f"; exit 2; }; done
fail=0

# 1. The vertical NOSTROMO brand disc is GONE — markup and rule.
#    index.html:1374 <div class="lc-brand">NOSTROMO</div>, styled :476 writing-mode:vertical-rl
#    + border-radius:var(--radius-pill) on --accent-2. That is the "weird circle".
grep -qE '<div class="lc-brand"' "$H" && { echo "FAIL: the .lc-brand disc is still in the markup"; fail=1; }
grep -qE '\.lc-brand\{' "$H" && { echo "FAIL: the .lc-brand rule still exists — dead CSS invites its return"; fail=1; }

# 2. NO stardate anywhere — the span, the id, AND the JS that computes it.
for pat in 'stardate' 'STARDATE' 'Stardate'; do
  grep -q "$pat" "$H" && { echo "FAIL: '$pat' still present in index.html"; fail=1; }
done
grep -qiE 'function stardate|renderStardate|getElementById\(.stardate' "$J" \
  && { echo "FAIL: the stardate computation is still in app.js — removing the span alone leaves dead code"; fail=1; }

# 3. The online indicator is the LEFTMOST item in the orange footer.
#    #lcars-foot is background:var(--frame) — the orange band. "left bottom corner" means first child,
#    not merely present: it was already present, sitting SECOND behind the stardate.
foot=$(grep -oE '<footer id="lcars-foot".*</footer>' "$H")
[ -n "$foot" ] || { echo "FAIL: VACUOUS — no #lcars-foot footer found to inspect"; exit 1; }
first=$(printf '%s' "$foot" | sed -E 's/^<footer[^>]*>//' | grep -oE '^<span[^>]*>' )
printf '%s' "$first" | grep -qE 'id="footonline"|class="[^"]*\bonline\b' \
  || { echo "FAIL: the online indicator is not the FIRST item in the orange footer (first is: ${first:-none})"; fail=1; }

# 4. NON-VACUITY: the footer must still exist and still be the orange frame band, or this could
#    pass by deleting the footer entirely.
grep -qE '\[data-theme="lcars"\] #lcars-foot\{[^}]*background:var\(--frame\)' "$H" \
  || { echo "FAIL: VACUOUS — #lcars-foot is no longer the orange frame band"; fail=1; }

[ "$fail" = 0 ] && echo "PASS: brand disc removed, no stardate, online is leftmost in the orange footer"
exit $fail
