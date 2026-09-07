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

# 1. A VARIABLE file may not be declared under more than one static weight -- that is the
#    case a font-weight RANGE exists for. A STATIC file legitimately can be: the icon face
#    is one static woff2 deliberately declared at each weight its host families declare,
#    because Chrome buckets a family's faces by weight BEFORE applying unicode-range
#    (measured: a weight-mismatched icon face is never consulted at all, while
#    document.fonts.check still reports true). Flagging that was a FALSE POSITIVE from
#    reading the declaration instead of the file, so this now opens the woff2.
#
#    fvar detection is dependency-free ON PURPOSE: a woff2's table DIRECTORY is uncompressed,
#    so the tags are readable without brotli or fontTools (neither is installed system-wide
#    here). Cross-checked against fontTools on all 8 shipped faces -- both agree exactly.
dupes=$(python3 - "$F" "$R/flagbridge/viewer/assets/fonts" <<'PYFVAR'
import re,sys,collections,struct,os
css=open(sys.argv[1]).read(); FONTDIR=sys.argv[2]
KNOWN=['cmap','head','hhea','hmtx','maxp','name','OS/2','post','cvt ','fpgm','glyf','loca',
 'prep','CFF ','VORG','EBDT','EBLC','gasp','hdmx','kern','LTSH','PCLT','VDMX','vhea','vmtx',
 'BASE','GDEF','GPOS','GSUB','EBSC','JSTF','MATH','CBDT','CBLC','COLR','CPAL','SVG ','sbix',
 'acnt','avar','bdat','bloc','bsln','cvar','fdsc','feat','fmtx','fvar','gvar','hsty','just',
 'lcar','mort','morx','opbd','prop','trak','Zapf','Silf','Glat','Gloc','Feat','Sill']
def b128(b,o):
    v=0
    for _ in range(5):
        by=b[o]; o+=1; v=(v<<7)|(by&0x7f)
        if not (by&0x80): return v,o
    raise ValueError
def is_variable(path):
    try:
        b=open(path,'rb').read()
        if len(b)<48 or struct.unpack('>I',b[0:4])[0]!=0x774F4632: return None
        n=struct.unpack('>H',b[12:14])[0]; o=48
        for _ in range(n):
            fl=b[o]; o+=1; idx=fl&0x3f
            if idx==0x3f:
                tag=b[o:o+4].decode('latin1'); o+=4
            else:
                tag=KNOWN[idx]
            _ol,o=b128(b,o)
            tv=(fl>>6)&0x3
            transformed=(tv==0) if tag in ('glyf','loca') else (tv!=0)
            if transformed: _tl,o=b128(b,o)
            if tag=='fvar': return True
        return False
    except Exception:
        return None
seen=collections.defaultdict(list)
for blk in re.findall(r'@font-face\s*\{[^}]*\}', css):
    fam=re.search(r"font-family:\s*'([^']+)'", blk)
    wt =re.search(r'font-weight:\s*([0-9]+)\s*;', blk)
    src=re.search(r"url\('([^']+)'\)", blk)
    if fam and wt and src: seen[(fam.group(1), src.group(1))].append(wt.group(1))
for (fam,src),wts in sorted(seen.items()):
    if len(wts) <= 1: continue
    var = is_variable(os.path.join(FONTDIR, os.path.basename(src)))
    print(f"{fam}|{src}|{','.join(wts)}|" + ("UNREADABLE" if var is None else ("VARIABLE" if var else "STATIC")))
PYFVAR
)
if [ -n "$dupes" ]; then
  while IFS='|' read -r fam src wts why; do
    case "$why" in
      UNREADABLE) echo "CHECK_BROKEN: '$fam' shares $(basename "$src") across weights ($wts) but the file could not be read, so variable-vs-static cannot be told"; fail=1 ;;
      VARIABLE)   echo "FAIL: '$fam' declares ONE VARIABLE file ($(basename "$src")) at $(echo "$wts" | tr ',' ' ' | wc -w) static weights ($wts) — a variable font needs a font-weight RANGE"; fail=1 ;;
      STATIC)     : ;;   # deliberate and correct — see the note above
    esac
  done <<< "$dupes"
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
