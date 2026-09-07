#!/usr/bin/env bash
# The question card's HEADER must read as a BAND, not as a row on the card ground.
#
# FOUND BY EYE, then MEASURED. Opening the 1440 mockup and the 1440 production render side by
# side and sampling the pixels (not squinting at them):
#
#   card              mockup band   production band   card body ground
#   HIGH    (q1/q17)  #cc6666       #cc6666           #141019     <- already correct
#   ROUTINE (q2/q9)   #664466       #1c1b22           #141019     <- 8 RGB steps off the ground
#
# So the divergence is the ROUTINE card only, and the reported symptom ("no fill") is not quite
# it: `.qhdr` DOES set `background:var(--surface-raised)`. That is why a presence test — even a
# has-a-background test — passes forever. #1c1b22 on #141019 is a fill you cannot see.
#
# THIS CHECK IS DELIBERATELY COLOUR-AGNOSTIC, because the right colour is an OPERATOR CALL that
# is not settled:
#   * the mockup paints the routine band --accent-4 (#664466), the section-band token;
#   * the operator directive recorded at index.html:905 says "You keep purple for section headers
#     and avoid the use of purple within sections", and a question card is an item INSIDE the
#     Fleet Inbox section (index.html:510). Painting it accent-4 is the exact move that was made
#     for `.feed .fh` / `.shipbar` and then reverted for that reason.
# Both cannot be honoured. So this asserts the part that holds EITHER WAY: the header must be a
# band. It passes if the header takes the section fill (if the operator rules for the mockup) OR
# the operator-ACCEPTED interior-band treatment already used by `.feed .fh` / `.shipbar` — same
# shape, same face, fill dropped to the interior surface. It fails on what is there now, which is
# neither.
#
# EXIT  0 pass · 1 the header is not a band · 2 CHECK_BROKEN (inputs unreadable / reference gone)
set -uo pipefail
R="$(cd "$(dirname "$0")/.." && pwd)"
H="$R/flagbridge/viewer/index.html"
[ -r "$H" ] || { echo "CHECK_BROKEN: cannot read $H"; exit 2; }

fail() { echo "FAIL: $1"; exit 1; }
ok()   { printf '  \033[32mok\033[0m  %s\n' "$1"; }

# Extract ONE rule body by selector, so every assertion is about THAT element. Testing the whole
# stylesheet for `text-transform` proves nothing about the question header.
rule() { python3 - "$H" "$1" <<'CSSPY'
import re, sys, pathlib
css = pathlib.Path(sys.argv[1]).read_text()
sel = sys.argv[2]
# Strip comments FIRST: this stylesheet is heavily commented and a /* ... { ... */ comment
# derails brace matching. Then drop @media/@supports WRAPPERS but keep their contents, so a
# rule inside a breakpoint is found under its own selector instead of being swallowed.
# Without both steps the extractor returned a breakpoint's `.qhdr{font-size:12px}` as if it
# were the element's whole rule — a verdict about the wrong subject, which is the defect
# class this file exists to catch, committed inside the check itself.
css = re.sub(r'/\*.*?\*/', '', css, flags=re.S)
css = re.sub(r'@(?:media|supports)[^{]*\{', '', css)
out = []
for m in re.finditer(r'([^{}]+)\{([^{}]*)\}', css):
    if any(x.strip() == sel for x in m.group(1).split(',')):
        out.append(' '.join(m.group(2).split()))
# EVERY matching rule, joined: a property set in one rule still applies to the element.
print(' | '.join(out))
CSSPY
}

# --- NON-VACUITY FIRST. The reference treatment must exist, or "matches the reference" is a
# --- comparison against nothing and this check would pass by having no standard to hold to.
REF="$(rule '[data-theme="lcars"] .shipbar')"
[ -n "$REF" ] || { echo "CHECK_BROKEN: no [data-theme=\"lcars\"] .shipbar rule — the operator-accepted interior-band treatment is the reference this check compares against, and it is gone"; exit 2; }
for p in font-family text-transform letter-spacing border-radius background; do
  printf '%s' "$REF" | grep -q "$p" \
    || { echo "CHECK_BROKEN: the reference band (.shipbar) has no '$p' — it is no longer a band, so it cannot define one"; exit 2; }
done
ok "reference in-section band treatment present on .shipbar (font-family, caps, letter-spacing, radius, fill)"

BASE="$(rule '.qhdr')"
LC="$(rule '[data-theme="lcars"] .qhdr')"
BOTH="$BASE $LC"
[ -n "$BASE" ] || { echo "CHECK_BROKEN: no .qhdr rule at all"; exit 2; }

# --- 1. Does the header take the SECTION fill? (the mockup's answer)
section_fill=0
printf '%s' "$BOTH" | grep -qE 'background:[^;]*var\(--accent-4\)' && section_fill=1

# --- 2. Or the operator-ACCEPTED interior-band treatment? Shape carries the band when the fill
# ---    is dropped to the interior surface, so ALL of these are required together — a header
# ---    with the fill and none of the shape is the row we already have.
band_shape=1
missing=""
for p in font-family text-transform letter-spacing border-radius; do
  printf '%s' "$BOTH" | grep -q "$p" || { band_shape=0; missing="$missing $p"; }
done

if [ "$section_fill" -eq 1 ]; then
  ok "the question header takes the section band fill (--accent-4), as the mockup draws it"
elif [ "$band_shape" -eq 1 ]; then
  ok "the question header carries the interior-band treatment (.feed .fh / .shipbar parity)"
else
  fail "the question card header is NOT a band. It has neither the section fill (--accent-4) nor the
       operator-accepted interior-band treatment — missing:$missing
       Its fill is var(--surface-raised) = #1c1b22 against a #141019 card body: 8 RGB steps, which
       is why this survived every has-a-background test.
       rule: ${BOTH:0:200}"
fi

# --- 3. Do not flatten the HIGH band. It was measured PIXEL-EXACT against the mockup (#cc6666);
# ---    a 'fix' that gives every card one treatment would lose the severity signal that already
# ---    works. This arm exists to make that regression impossible.
printf '%s' "$(rule '[data-theme="lcars"] .qcard.high .qhdr')" | grep -qE 'background:[^;]*var\(--crit\)' \
  || fail "the HIGH question band no longer resolves to var(--crit) — it matched the mockup exactly (#cc6666) and must not be flattened"
ok "the HIGH band still resolves to var(--crit) — the half that already matched the mockup is intact"

echo "PASS: the question card header reads as a band, and HIGH keeps its own fill"
exit 0
