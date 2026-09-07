#!/usr/bin/env bash
# Operator 2026-09-07, with two screenshots of the command-bar pills and the footer wordmark:
#   "the font is showing weird artifacts, can we fix the font?"
#
# fonts.css's own comment says these are Google VARIABLE fonts and "one latin woff2 per family
# covers every weight declared below" -- then declares Antonio as FOUR static @font-face rules at
# weight 400 / 500 / 600 / 700, every one pointing at the SAME antonio-latin.woff2. A variable font
# declared at a single static weight gives the browser no instruction to move the wght axis, so it
# renders the default instance and SYNTHESISES the heavier weights. Synthetic emboldening on an
# already-condensed display face is precisely the smeared, uneven stroke the operator photographed.
#
# The fix is ONE @font-face per family carrying the axis RANGE (Antonio wght 100-700, Inter 100-900),
# plus font-synthesis:none so a genuinely missing weight fails VISIBLY instead of smearing.
set -uo pipefail
R="$(cd "$(dirname "$0")/.." && pwd)"
F="$R/flagbridge/viewer/assets/fonts.css"; H="$R/flagbridge/viewer/index.html"
for f in "$F" "$H"; do [ -r "$f" ] || { echo "CHECK_BROKEN: cannot read $f"; exit 2; }; done
fail=0

# 1. No family may declare the SAME src file under more than one static weight.
dupes=$(python3 - "$F" <<'PY'
import re,sys,collections
css=open(sys.argv[1]).read()
seen=collections.defaultdict(list)
for blk in re.findall(r'@font-face\s*\{[^}]*\}', css):
    fam=re.search(r"font-family:\s*'([^']+)'", blk)
    wt =re.search(r'font-weight:\s*([0-9]+)\s*;', blk)      # a RANGE has a space, so this is static-only
    src=re.search(r"url\('([^']+)'\)", blk)
    if fam and wt and src: seen[(fam.group(1), src.group(1))].append(wt.group(1))
for (fam,src),wts in sorted(seen.items()):
    if len(wts) > 1: print(f"{fam}|{src}|{','.join(wts)}")
PY
)
if [ -n "$dupes" ]; then
  while IFS='|' read -r fam src wts; do
    echo "FAIL: '$fam' declares ONE file ($(basename "$src")) at $(echo "$wts" | tr ',' ' ' | wc -w) static weights ($wts) — a variable font needs a font-weight RANGE, or the browser synthesises the heavier ones"
  done <<< "$dupes"
  fail=1
fi

# 2. font-synthesis must be off, so a missing weight is visible rather than smeared.
grep -qE 'font-synthesis:\s*none' "$F" "$H" \
  || { echo "FAIL: font-synthesis is not disabled — a weight the file cannot provide gets faked instead of failing visibly"; fail=1; }

# 3. NON-VACUITY: there must still BE @font-face rules and the woff2 files they name.
n=$(grep -c '@font-face' "$F")
[ "$n" -ge 3 ] || { echo "FAIL: VACUOUS — only $n @font-face rules; this cannot pass by deleting the fonts"; fail=1; }
for w in $(grep -oE "url\('/assets/fonts/[^']+\.woff2'\)" "$F" | sed "s|.*fonts/||;s|'.*||" | sort -u); do
  [ -f "$R/flagbridge/viewer/assets/fonts/$w" ] || { echo "FAIL: fonts.css names $w but the file is absent"; fail=1; }
done

[ "$fail" = 0 ] && echo "PASS: variable fonts declared by weight range, no synthetic weights"
exit $fail
