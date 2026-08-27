#!/usr/bin/env python3
"""Gate S5.2 (personas actually run — REAL-CAPTURE-GROUNDED): every status==verified row must have
(a) personas ⊆ personas_run (every declared lens claimed run), (b) each personas_run lens NAMED in the
row's own evidence, AND (c) the row's evidence must carry a DENSITY of REAL capture/exec markers that
scales with the lens count — proving the grounding rests on genuine captured output, not prose.

HARDENING v3 (completion-panel finding CP1951-1/3, 2026-08-26 — the "prose-satisfiable gate" false-green):
The completion adversary panel proved v2 was a FALSE-GREEN: personas_run is a 100% MIRROR of personas on
all 600 rows (zero independent run-signal), and v2 graded a lens 'run' merely by its NAME appearing in
prose. The re-instrument came out heterogeneous — some lanes did genuine per-lens captures (real
governance both-halves clr1→404/admin→200, real a11y semantic IDs, security/fuzz batteries), but others
(e.g. sd4 P4c: 0 hard capture markers, 182 prose lens tags) were pure PROSE re-labeling. v2 could not
tell them apart. This is materially weaker than the both-halves gate, which requires a hard psql/redis
exec marker. v3 closes it: a row's persona grounding must contain at least ceil(len(personas_run)/2)
REAL capture markers (broad set covering the heterogeneous lenses: psql/redis DB output, HTTP/curl
request-response, published semantic test-IDs for a11y). A pure-prose grounding (0 markers) FAILS; a
genuine per-lens battery PASSES. This does NOT require per-lens marker definitions (a huge task) but
does require the grounding to rest on real captured evidence, not narrative.

Exit: 0 = MET; 1 = VIOLATED (declared lens missing, lens ungrounded by name, or insufficient real
capture density = prose-theatre); 2 = CHECK_BROKEN."""
import os as _nostromo_os
if _nostromo_os.environ.get("NOSTROMO_LIVE_OPT_IN") != "1":
    raise SystemExit('This helper can affect a running system. Review it in an isolated test account before setting NOSTROMO_LIVE_OPT_IN=1.')

import json, subprocess, sys, re, math
SD = '/home/reviewer/src/sampleproject'
LEDGER = 'Documentation/verification/mcp/coverage-ledger.jsonl'

def sh(*a):
    return subprocess.run(a, capture_output=True, text=True).stdout

subprocess.run(['git', '-C', SD, 'fetch', 'origin', 'main', '--quiet'], capture_output=True)
data = sh('git', '-C', SD, 'show', f'origin/main:{LEDGER}')
rows = [json.loads(l) for l in data.splitlines() if l.strip()]
if len(rows) < 500:
    print(f"CHECK_BROKEN: ledger read only {len(rows)} rows", file=sys.stderr); sys.exit(2)

def paths(ref):
    return [t.split('#')[0].strip().split(' ')[0] for t in (ref or '').split(';') if t.strip()]

cache = {}
def body(p):
    if p not in cache:
        cache[p] = sh('git', '-C', SD, 'show', f'origin/main:{p}')
    return cache[p]

# REAL capture/exec markers — broad enough for the heterogeneous lenses, but each is genuine captured
# output (a command, a DB row, an HTTP response, a published semantic identifier), NOT prose that merely
# names a lens. Counts OCCURRENCES so the density check reflects how much real evidence is present.
# STRONG markers only — each is a real command invocation, a real command/response line, or a real
# published identifier. Deliberately EXCLUDES a bare status code (200/401/…) or a bare "rows=N", which
# prose narrative contains just as readily as a genuine capture (the CP1951 false-green vector).
CAP = re.compile(
    r'psql\b|PGPASSWORD|\\dt\b|-\[\s*RECORD|\(\s*\d+\s+rows?\s*\)|\n\s*[-]{2,}\+[-]{2,}'          # PG (real output)
    r'|redis-cli|\bHGETALL\b|\bHKEYS\b|\bXRANGE\b|\bXLEN\b|\bLRANGE\b|\bSMEMBERS\b|\bZRANGE\b'      # redis (real cmd/output)
    r'|\bZSCORE\b|\bZCARD\b|\bZADD\b|\bTTL\b|\(integer\)|\(nil\)'
    r'|curl\s+-[A-Za-z]|HTTP/\d(?:\.\d)?\s+\d{3}|\bGET\s+/[a-z]|\bPOST\s+/[a-z]|\bPATCH\s+/[a-z]|\bDELETE\s+/[a-z]'  # real HTTP req/resp line
    r'|haos\.[a-z][a-z0-9_.]{4,}'                                                                    # published a11y semantic id
    , re.I)

scanned = 0
viol = []
for r in rows:
    if r.get('status') != 'verified':
        continue
    p = set(r.get('personas') or [])
    pr = set(r.get('personas_run') or [])
    if not p:
        continue
    scanned += 1
    txt = ' '.join(body(x) for x in paths(r.get('evidence_ref', '')) if x)
    low = txt.lower()
    reasons = []
    if not p <= pr:
        reasons.append(f"declared-not-run {sorted(p - pr)}")
    ungr = [lens for lens in sorted(pr) if lens.lower() not in low]
    if ungr:
        reasons.append(f"lenses not named in evidence {ungr}")
    # (c) real-capture density: >= ceil(#lenses / 2) genuine capture markers in the row's evidence.
    need = max(1, math.ceil(len(pr) / 2))
    have = len(CAP.findall(txt))
    if have < need:
        reasons.append(f"prose-theatre: only {have} real capture markers, need >={need} for {len(pr)} lenses")
    if reasons:
        viol.append(f"{r.get('cluster')}/{(r.get('name') or r.get('screen'))}: " + "; ".join(reasons))

if scanned < 500:
    print(f"CHECK_BROKEN: only {scanned} persona-declaring verified rows scanned", file=sys.stderr); sys.exit(2)

if viol:
    print(f"VIOLATED: {len(viol)}/{scanned} verified rows fail real-capture-grounded personas "
          f"(name-grounded + >=ceil(lenses/2) genuine capture markers)")
    for v in viol[:25]:
        print(f"  {v}")
    if len(viol) > 25:
        print(f"  ... +{len(viol)-25} more")
    sys.exit(1)
print(f"MET: all {scanned} verified rows — personas ⊆ personas_run, every lens named in evidence, "
      f"and grounding rests on real captured markers (not prose)")
sys.exit(0)
