#!/usr/bin/env bash
# Operator 2026-09-07, with two screenshots of the command-bar pills and the footer wordmark:
#   "the font is showing weird artifacts, can we fix the font?"
#
# WHAT THIS ACTUALLY GUARDS -- and what it does NOT, because the original rationale was
# MEASURED FALSE on 2026-09-07 and a check whose stated premise is wrong misleads every
# future reader of it.
#
# THE ORIGINAL CLAIM (mine): fonts.css declared Antonio as FOUR @font-face rules at weight
# 400/500/600/700, all pointing at one variable antonio-latin.woff2, so the browser rendered
# the default instance and SYNTHESISED the heavier weights -- the operator's smeared strokes.
#
# THE MEASUREMENT REFUTES IT. The files ARE variable (fontTools: antonio-latin.woff2 fvar
# wght min=100 default=400 max=700; inter-latin.woff2 min=100 max=900). But Chrome already
# applied the axis from the single-value font-weight descriptor. Identical text at 100px,
# measured in-page against an EXPLICIT font-variation-settings, under the ORIGINAL four-rule
# CSS:
#
#     font-weight:400  1038.23   fvs wght 400  1038.23
#     font-weight:500  1050.78   fvs wght 500  1050.78
#     font-weight:600  1063.78   fvs wght 600  1063.78
#     font-weight:700  1099.17   fvs wght 700  1099.17
#
# font-weight:N == font-variation-settings wght N at every weight, and 700 != 400. The axis
# was being applied; nothing was synthesised. Rendering the command-bar pills and the footer
# wordmark before and after the range rewrite produced BYTE-IDENTICAL PNGs.
#
# SO THIS CHECK IS DECLARATION HYGIENE, NOT AN ARTIFACT FIX. One ranged @font-face per
# variable family is still right -- N static rules make the browser build N FontFace objects
# from one file (measured: document.fonts listed Antonio 400, 600 and 700 before; one
# "Antonio 100 700" after) -- and font-synthesis:none keeps a genuinely missing weight
# visible rather than smeared. Neither claim is "this is why the font looked wrong".
# Do not re-attach the synthesis story to this check without re-measuring it.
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
