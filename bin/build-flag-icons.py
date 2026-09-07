#!/usr/bin/env python3
# Rebuild flagbridge/viewer/assets/fonts/nostromo-flag-icons.woff2 — the self-hosted webfont that
# covers EVERY non-latin symbol the console renders (arrows, geometric shapes, control glyphs), so
# no glyph falls through to a system face mid-string ("fonts still janky", the operator's report).
#
# The console renders 32 BMP symbol codepoints above the latin @font-face range. DejaVuSansMono
# has 31 of them; the 32nd, U+2913 (⤓), lives in DejaVuSerif — so this SUBSETS both and MERGES.
# U+1F512 (🔒, a lock EMOJI) is deliberately NOT covered: no local text font carries it and
# the browser renders colour emoji via the OS emoji font by design, which is not the janky-text bug.
#
# Requires fonttools + brotli (pip install fonttools brotli, e.g. in a venv).
# Usage:  python3 bin/build-flag-icons.py flagbridge/viewer/assets/fonts/nostromo-flag-icons.woff2

import os as _nostromo_os
if _nostromo_os.environ.get("NOSTROMO_LIVE_OPT_IN") != "1":
    raise SystemExit('This helper can affect a running system. Review it in an isolated test account before setting NOSTROMO_LIVE_OPT_IN=1.')

import sys, subprocess, tempfile, os
from fontTools.ttLib import TTFont
from fontTools.subset import Subsetter, Options
from fontTools.merge import Merger

DSM = '/usr/share/fonts/truetype/dejavu/DejaVuSansMono.ttf'
SERIF = '/usr/share/fonts/truetype/dejavu/DejaVuSerif.ttf'
OUT = sys.argv[1]

# The FULL set of BMP text symbols the console renders above the latin range (U+1F512 🔒 is an
# emoji, correctly rendered by the OS emoji font, so it is deliberately NOT here).
MONO_CPS = [0x2190,0x2192,0x21A9,0x21B3,0x21CA,0x21E5,0x2264,0x2265,0x2301,0x23CE,0x23CF,0x2423,
            0x25A4,0x25B6,0x25C0,0x25C2,0x25CB,0x25CF,0x25E4,0x270E,
            0x238B,0x259A,0x25A5,0x25A6,0x25B8,0x25C8,0x25F1,0x2691,0x2693,0x2699,0x2713,0x2715]
SERIF_CPS = [0x2913]  # ⤓ — the only symbol DejaVuSansMono lacks; taken from DejaVuSerif

def subset_to(src, cps, path):
    f = TTFont(src)
    opts = Options()
    opts.name_IDs = ['*']; opts.recalc_bounds = True; opts.notdef_outline = True
    opts.layout_features = []; opts.glyph_names = True; opts.drop_tables += ['DSIG','MATH','FFTM','GPOS','GSUB','GDEF','LTSH','hdmx','VDMX','kern']
    ss = Subsetter(options=opts); ss.populate(unicodes=cps); ss.subset(f)
    f.save(path)
    return f

with tempfile.TemporaryDirectory() as td:
    a = os.path.join(td,'mono.ttf'); b = os.path.join(td,'serif.ttf'); m = os.path.join(td,'merged.ttf')
    subset_to(DSM, MONO_CPS, a)
    subset_to(SERIF, SERIF_CPS, b)
    merged = Merger().merge([a, b])
    # rename the family so it is not "DejaVu" (Bitstream Vera license note in SOURCES.md)
    for rec in merged['name'].names:
        if rec.nameID in (1,3,4,6,16):
            rec.string = 'NOSTROMO Flag Icons'.encode(rec.getEncoding()) if isinstance(rec.string,(bytes,)) else 'NOSTROMO Flag Icons'
    merged['name'].setName('NOSTROMO Flag Icons',1,3,1,0x409)
    merged['name'].setName('Regular',2,3,1,0x409)
    merged['name'].setName('NOSTROMO Flag Icons',4,3,1,0x409)
    merged['name'].setName('NOSTROMO-Flag-Icons',6,3,1,0x409)
    merged.flavor = 'woff2'
    merged.save(OUT)

# verify coverage
chk = TTFont(OUT); cmap = chk.getBestCmap()
want = MONO_CPS + SERIF_CPS
missing = [c for c in want if c not in cmap]
print(f"built {OUT}: {os.path.getsize(OUT)} bytes, cmap has {len([c for c in want if c in cmap])}/{len(want)}")
print("MISSING:", ' '.join(f'U+{c:04X}' for c in missing) or 'none')
sys.exit(1 if missing else 0)
