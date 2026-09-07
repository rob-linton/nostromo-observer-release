#!/usr/bin/env bash
# Operator 2026-09-07: "the font is showing weird artifacts, can we fix the font?"
#
# WHY THIS CHECK EXISTS ALONGSIDE check-font-no-synthetic-weights.sh, AND WHY THAT ONE IS NOT ENOUGH:
# that check went GREEN while the operator's artifacts were still on screen. It measures DECLARATION
# HYGIENE (variable axis declared once), which #494 proved is NOT the cause — before/after renders
# were byte-identical. Measuring the adjacent property and passing is the exact defect this programme
# keeps rediscovering, and it happened here in a check written to catch an operator complaint.
#
# THE REAL CAUSE, measured by w3 with CDP CSS.getPlatformFontsForNode: ◈ in the wordmark and ▥ in the
# PANEL pill each render 1 glyph from DejaVu Sans inside otherwise-100%-Antonio text. A mid-string
# face change IS a visible artifact. The mechanism is arithmetic, not opinion: the UI uses glyphs at
# U+25A4..U+2693 while every @font-face declares unicode-range U+0000-00FF plus a short latin tail.
# A glyph outside the subset cannot come from the webfont, so the browser MUST substitute.
set -uo pipefail
R="$(cd "$(dirname "$0")/.." && pwd)"
V="$R/flagbridge/viewer/index.html"; F="$R/flagbridge/viewer/assets/fonts.css"
for f in "$V" "$F"; do [ -r "$f" ] || { echo "CHECK_BROKEN: cannot read $f"; exit 2; }; done

python3 - "$V" "$F" <<'PY'
import re,sys
html=open(sys.argv[1],encoding="utf-8").read()
css =open(sys.argv[2],encoding="utf-8").read()

# The codepoints the DECLARED subsets can serve.
ranges=[]
for blk in re.findall(r'unicode-range:\s*([^;]+);', css):
    for part in blk.split(','):
        part=part.strip().upper().replace('U+','')
        if not part: continue
        if '-' in part:
            a,b=part.split('-',1)
            try: ranges.append((int(a,16),int(b,16)))
            except ValueError: pass
        else:
            try: ranges.append((int(part,16),int(part,16)))
            except ValueError: pass
if not ranges:
    print("FAIL: VACUOUS - no unicode-range declared anywhere; cannot reason about coverage"); sys.exit(1)
covered=lambda cp: any(a<=cp<=b for a,b in ranges)

# Glyphs the UI actually renders, taken from TEXT NODES only — an emoji in a CSS comment is not
# on screen, and counting it would make this check cry wolf.
text=re.sub(r'<(script|style)\b.*?</\1>','',html,flags=re.S|re.I)
text=re.sub(r'<!--.*?-->','',text,flags=re.S)
text=re.sub(r'<[^>]+>',' ',text)
bad=sorted({c for c in text if ord(c)>0x2000 and not covered(ord(c)) and c.strip()})

if bad:
    detail=', '.join(f"{c} U+{ord(c):04X}" for c in bad[:12])
    print(f"FAIL: {len(bad)} glyph(s) rendered in the UI fall OUTSIDE every declared unicode-range, so "
          f"the browser must substitute a system face mid-string -- a visible artifact: {detail}")
    print("      Fix by covering them (subset the webfont to include them, or render them from an "
          "icon set that IS covered), not by re-declaring weights.")
    sys.exit(1)
print(f"PASS: every UI glyph above U+2000 is inside a declared unicode-range ({len(ranges)} ranges); no mid-string fallback")
PY
