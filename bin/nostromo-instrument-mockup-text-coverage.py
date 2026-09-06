#!/usr/bin/env python3
"""I17 `mockup-text-coverage` — a mockup region whose TEXT production does not render.

THE ESCALATION THIS CLOSES (oracle-blindspot / fidelity_oracle_misses_inbox_card,
2026-09-06T23:38:52, the oldest item on the board)
    A controller render-diff of the mockup at 1440 against production found the
    Fleet Inbox question cards lacked the mockup's context paragraph, per-option
    rationale and RECOMMENDED badge — "while the fidelity oracle reports 8/8
    groups PASSING". Same shape as the purple band: a real visual difference that
    every mechanical check passed over.

WHY EVERY EXISTING CHECK MISSED IT, precisely
    The existing fidelity cases (`fid_sweep_pills`, `fid_ship_card`, ...) assert a
    region EXISTS and is styled. `.qcontext` DOES exist in production — it has
    since #308 (2026-09-06T08:32, fifteen hours BEFORE the escalation was filed),
    and the served binary carries it. So a structural oracle is right to pass.

    The gap is that production emits it CONDITIONALLY:

        app.js:1592   const ctx = c.context ? `<p class="qcontext">…</p>` : '';

    A question whose `context` is empty renders NO paragraph at all, while the
    mockup always shows one. The element is in the code, so presence-checks pass;
    the card on screen is still a visible SUBSET of the design. That is the class:

        A MOCKUP REGION THAT ALWAYS CARRIES TEXT, WHOSE PRODUCTION COUNTERPART IS
        ABSENT **OR** EMITTED BEHIND A DATA GUARD.

    Both arms matter. Absent is the obvious one; guarded is the one that shipped,
    survived 8.8h as an escalation, and would have survived the next audit too.

WHAT IT CHECKS, per mapped region
    1. PREMISE   the mockup still contains that class WITH TEXT. If the mockup was
                 rewritten the map is stale and this says so LOUDLY rather than
                 passing on a region that no longer exists.
    2. PRESENCE  the production counterpart class appears in the production source.
                 Absent -> production does not render this region at all.
    3. GUARD     the emitter is not wrapped in a truthiness ternary / `if` on a data
                 field — unless the map declares WHY that is by design. A declared
                 reason is required, exactly like I16's `operator_decision`: a
                 conditional region may be legitimate, but it may never be SILENT.

WHAT THIS DOES **NOT** ESTABLISH
    * It does not look at pixels. It reads the mockup's markup and production's
      emitter source. A region can be present, unguarded, and still visually wrong
      (that is DIRECTIVE #4's job, and I16's).
    * It does not prove the rendered TEXT matches — only that production has an
      unguarded path that renders text into the corresponding region.
    * Its coverage is exactly the REGION_MAP below. A mockup region nobody mapped
      is not checked — so the map's completeness is a human input, and the premise
      arm is what stops the map from silently rotting.

NON-VACUITY
    `checked` is the number of mapped regions whose mockup premise held. VACUOUS
    (never a pass) when the mockup or the production sources cannot be read, when
    the mockup carries no question card, or when NO mapped region is still present
    in the mockup (a wholly stale map measures nothing).

ENV: NOSTROMO_MOCKUP / NOSTROMO_VIEWER_DIR override the two subjects (both default
     inside lib.repo_root(), so -- unlike the pinned-subject defect found in I15 --
     this instrument CAN be pointed at another tree and therefore CAN be starved).

EXIT: 0 pass · 1 fail · 2 vacuous.
"""
from __future__ import annotations

import html
import importlib.util
import os
import pathlib
import re
import sys

IDENT = "I17"
SLUG = "mockup-text-coverage"

try:
    _p = pathlib.Path(__file__).resolve().with_name("nostromo-instrument-lib.py")
    _s = importlib.util.spec_from_file_location("nostromo_instrument_lib", _p)
    lib = importlib.util.module_from_spec(_s)
    _s.loader.exec_module(lib)
except Exception as _e:  # pragma: no cover
    print(f"[{IDENT} {SLUG}] VACUOUS checked=0 findings=0 :: cannot load lib ({_e})")
    sys.exit(2)

# mockup class -> production class. `conditional_ok` documents a guard that is by
# DESIGN; anything else guarded is a finding. Kept in-file so a rename in either
# source breaks the premise arm loudly instead of drifting.
REGION_MAP = [
    {"mockup": "shiptag",  "prod": "ship-tag",   "what": "the ship callsign tag"},
    {"mockup": "sev",      "prod": "sev",        "what": "the severity word"},
    {"mockup": "age",      "prod": "age",        "what": "the age of the question"},
    {"mockup": "qtext",    "prod": "qtext",      "what": "the question itself"},
    {"mockup": "qctx",     "prod": "qcontext",   "what": "the plain-English context paragraph"},
    {"mockup": "ol",       "prod": "qoptlabel",  "what": "each option's label"},
    {"mockup": "od",       "prod": "qeff",       "what": "each option's rationale line"},
    {"mockup": "recbadge", "prod": "rec",        "what": "the RECOMMENDED badge",
     "conditional_ok": "only the preferred option carries it — the mockup shows it on "
                       "one option too, so the guard matches the design"},
    {"mockup": "why",      "prod": "why",        "what": "the ack hint under Answer"},
]


def mockup_text_classes(src: str) -> dict:
    """class -> a text sample, for text-bearing elements inside the question card."""
    card = re.search(r'<article class="qcard[^"]*".*?</article>', src, re.S)
    if not card:
        return {}
    out: dict = {}
    for m in re.finditer(r'<\w+[^>]*class="([^"]+)"[^>]*>([^<]{2,})', card.group(0)):
        txt = html.unescape(m.group(2)).strip()
        if not txt:
            continue
        for cls in m.group(1).split():
            out.setdefault(cls, txt)
    return out


def emitter_line(sources: dict, prod_cls: str):
    """-> (file, lineno, line) for the first line emitting class="<prod_cls>"."""
    pat = re.compile(r'class="[^"]*\b' + re.escape(prod_cls) + r'\b')
    for name, text in sources.items():
        for i, line in enumerate(text.splitlines(), 1):
            if pat.search(line):
                return name, i, line
    return None, None, None


def guard_of(line: str, prod_cls: str):
    """The data field guarding this emitter, or None when it is unconditional.

    CONTAINMENT, not proximity. The class must sit INSIDE a ternary's TRUE branch:
    a `X ?` before it with no closing `:` in between. The first cut asked only
    whether some ternary appeared on the same line, which reported `qoptlabel` as
    guarded by `o.recommended` -- that ternary guards the nested RECOMMENDED badge,
    and the label itself is emitted unconditionally. A check that cries wolf on a
    correct region is exactly the defect this instrument exists to catch, so the
    rule is containment.
    """
    m = re.search(r'class="[^"]*\b' + re.escape(prod_cls) + r'\b[^"]*"', line)
    if not m:
        return None
    idx = m.start()
    best = None
    for t in re.finditer(r'([A-Za-z_$][\w.$]*)\s*\?', line):
        if t.end() > idx:
            break
        # the class must not sit past this ternary's own `:` terminator
        if ":" in line[t.end():idx]:
            continue
        best = t.group(1)
    return best


def main() -> None:
    repo = lib.repo_root()
    mockup = pathlib.Path(os.environ.get("NOSTROMO_MOCKUP") or (
        repo / "PLANS/nostromo-flag-bridge/design/flag-bridge-console-lcars-mockup.html"))
    vdir = pathlib.Path(os.environ.get("NOSTROMO_VIEWER_DIR") or (repo / "flagbridge" / "viewer"))
    inputs = [str(mockup), str(vdir)]

    try:
        msrc = mockup.read_text(encoding="utf-8", errors="replace")
    except Exception as e:
        lib.vacuous(ident=IDENT, slug=SLUG, inputs=inputs,
                    reason=f"mockup unreadable at {mockup} ({e}) — cannot read the design")
        return

    regions = mockup_text_classes(msrc)
    if not regions:
        lib.vacuous(ident=IDENT, slug=SLUG, inputs=inputs,
                    reason=f"{mockup.name} carries no <article class=\"qcard\"> with text — "
                           f"there is no design region to compare against")
        return

    sources: dict = {}
    try:
        for p in sorted(vdir.rglob("*")):
            if p.is_file() and p.suffix in (".js", ".mjs", ".html"):
                sources[str(p.relative_to(vdir))] = p.read_text(encoding="utf-8", errors="replace")
    except Exception as e:
        lib.vacuous(ident=IDENT, slug=SLUG, inputs=inputs,
                    reason=f"production viewer sources unreadable under {vdir} ({e})")
        return
    if not sources:
        lib.vacuous(ident=IDENT, slug=SLUG, inputs=inputs,
                    reason=f"no .js/.mjs/.html under {vdir} — production markup is UNREADABLE, "
                           f"which is not the same as 'renders nothing'")
        return

    findings: list = []
    checked = 0
    for r in REGION_MAP:
        mcls, pcls = r["mockup"], r["prod"]
        if mcls not in regions:
            findings.append({
                "kind": "map_stale", "mockup_class": mcls,
                "why": f"the mockup no longer carries a text-bearing .{mcls} — this map entry "
                       f"measures nothing, so the coverage claim for {r['what']!r} is void",
            })
            continue
        checked += 1
        fname, lineno, line = emitter_line(sources, pcls)
        if line is None:
            findings.append({
                "kind": "region_not_rendered", "mockup_class": mcls, "prod_class": pcls,
                "what": r["what"], "mockup_text": regions[mcls][:70],
                "why": f"the mockup shows {r['what']} but NOTHING in the production viewer "
                       f"emits class=\"{pcls}\" — production renders no such region",
            })
            continue
        g = guard_of(line, pcls)
        if g and not r.get("conditional_ok"):
            findings.append({
                "kind": "region_conditional", "mockup_class": mcls, "prod_class": pcls,
                "what": r["what"], "guard": g, "where": f"{fname}:{lineno}",
                "mockup_text": regions[mcls][:70],
                "why": f"the mockup ALWAYS shows {r['what']}, but production emits it only when "
                       f"`{g}` is truthy — a card with an empty {g} renders a visible SUBSET of "
                       f"the design while every presence-check still passes. Make it "
                       f"unconditional; or FIX THE PRODUCER so the field is always populated "
                       f"(measured 2026-09-07: `context` and `options_json` are Option<String> "
                       f"with #[serde(default)] on ask_operator, and 2 of 6 real questions on "
                       f"this ship carry neither — the guard is CORRECT, the data is the gap). "
                       f"conditional_ok is for a guard that matches the DESIGN, never a way to "
                       f"silence a real subset.",
            })

    if checked == 0:
        lib.vacuous(ident=IDENT, slug=SLUG, inputs=inputs,
                    reason="no mapped region is still present in the mockup — the whole map is "
                           "stale, so this measured nothing")
        return

    detail = (f"{checked}/{len(REGION_MAP)} mapped region(s) present in {mockup.name}; "
              f"{len(findings)} finding(s) vs {len(sources)} production source file(s).")
    lib.emit(ident=IDENT, slug=SLUG, checked=checked, findings=findings,
             detail=detail[:140], inputs=inputs)


if __name__ == "__main__":
    try:
        main()
    except SystemExit:
        raise
    except Exception as e:
        try:
            lib.vacuous(ident=IDENT, slug=SLUG, inputs=["<crash>"],
                        reason=f"instrument crashed before it could measure: "
                               f"{type(e).__name__}: {e}")
        except Exception:
            print(f"[{IDENT} {SLUG}] VACUOUS checked=0 findings=0 :: crashed ({e})")
            sys.exit(2)
