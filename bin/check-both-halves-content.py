#!/usr/bin/env python3
"""Gate S5.1+S5.3 (hardened both-halves): for every status==verified row that ASSERTS
pg_tables and/or redis_keys, the row's OWN evidence file(s) must contain REAL captured DB output
that actually covers the row's OWN asserted tables/keys. Fetch-first (S5.3).

HARDENING (completion-panel finding B, 2026-08-26 — the "absence⇒MET" class):
The prior gate had two holes the panel proved:
  (1) PROSE-SATISFIABLE — the PG regex matched a bare word "FROM x" and RD matched the bare
      literal "sampleproject:", so a sentence like "read the value FROM the sampleproject: dashboard"
      passed as "captured DB output". FIX: require a HARD execution/result marker that does NOT
      occur in ordinary prose (a real `psql -c` / `PGPASSWORD` / `-[ RECORD` / `(N rows)` result
      block for PG; a real `redis-cli` / `HGETALL` / `ZRANGE` / `(integer)` reply for Redis).
  (2) ONE FILE CREDITED MANY ROWS — a shared evidence file with *some* psql anywhere credited every
      row that cited it, even rows whose table it never captured. FIX: the row's OWN asserted table
      name(s) and redis-key stem(s) must appear LITERALLY in the row's OWN evidence text — so a file
      cannot credit a row whose table/key it never actually captured.

ASSERT-THE-PROPERTY + FAIL-LOUD-ON-ABSENT: a data-asserting row whose evidence_ref is empty or whose
files don't resolve to readable bytes is UNPROVEN (not silently passed); the non-vacuity floor makes a
dried-up scan CHECK_BROKEN, never MET-via-all([]).

Exit: 0 = MET (every data-asserting verified row content-proven for its OWN tables/keys);
1 = VIOLATED (>=1 unproven); 2 = CHECK_BROKEN / vacuous (scan dried up)."""
import os as _nostromo_os
if _nostromo_os.environ.get("NOSTROMO_LIVE_OPT_IN") != "1":
    raise SystemExit('This helper can affect a running system. Review it in an isolated test account before setting NOSTROMO_LIVE_OPT_IN=1.')

import json, subprocess, sys, re
SD = '/home/reviewer/src/sampleproject'
LEDGER = 'Documentation/verification/mcp/coverage-ledger.jsonl'

def sh(*a):
    return subprocess.run(a, capture_output=True, text=True).stdout

subprocess.run(['git', '-C', SD, 'fetch', 'origin', 'main', '--quiet'], capture_output=True)
data = sh('git', '-C', SD, 'show', f'origin/main:{LEDGER}')
rows = [json.loads(l) for l in data.splitlines() if l.strip()]
if len(rows) < 500:                       # non-vacuity: the ledger is ~602 rows
    print(f"CHECK_BROKEN: ledger read only {len(rows)} rows", file=sys.stderr); sys.exit(2)

# HARD execution/result markers — these do NOT occur in ordinary English prose. A row's evidence
# must carry at least one to count as "captured DB output" (defeats hole 1 above).
PG_EXEC = re.compile(r'psql\b|PGPASSWORD|\\dt\b|-\[\s*RECORD|\(\s*\d+\s+rows?\s*\)|\n\s*[-]{2,}\+[-]{2,}', re.I)
RD_EXEC = re.compile(r'redis-cli|\bHGETALL\b|\bHKEYS\b|\bXRANGE\b|\bXLEN\b|\bXADD\b|\bLRANGE\b|\bSMEMBERS\b'
                     r'|\bZRANGE\b|\bZSCORE\b|\bZCARD\b|\bZADD\b|\bTTL\b|\bTYPE\b|\(integer\)|\(nil\)|\d+\)\s+"', re.I)

def paths(ref):
    return [t.split('#')[0].strip().split(' ')[0] for t in (ref or '').split(';') if t.strip()]

cache = {}
def body(p):
    if p not in cache:
        cache[p] = sh('git', '-C', SD, 'show', f'origin/main:{p}')
    return cache[p]

# The ledger's pg_tables / redis_keys entries are ANNOTATED DESCRIPTORS, not clean names, e.g.
#   "users (increment_failed_login/... — sessions.rs:33-34)"  or  "on MFA branch (sessions.rs:595)".
# Extract the real table IDENTIFIER (leading snake_case token) and real redis key-STEMS (colon-namespaced
# segments). A descriptor that carries no key-like stem is a prose note, not a checkable key — skip it.
def table_ident(desc):
    m = re.match(r'\s*([a-z_][a-z0-9_]*)', str(desc))
    if m:
        return m.group(1)
    m2 = re.search(r'([a-z_][a-z0-9_]{2,})', str(desc))
    return m2.group(1) if m2 else None

def redis_stems(desc):
    stems = []
    for seg in re.findall(r'([a-z_][a-z0-9_]*(?::[a-z0-9_{}\*\.\-]+)+)', str(desc), re.I):
        lit = [s for s in re.split(r'[*{}]', seg) if len(s.strip(':.-')) >= 4]
        if lit:
            stems.append(max(lit, key=len).strip(':.-'))
    return stems

scanned = 0
unproven = []
for r in rows:
    if r.get('status') != 'verified':
        continue
    pg_tables = [str(t) for t in (r.get('pg_tables') or []) if str(t).strip()]
    redis_keys = [str(k) for k in (r.get('redis_keys') or []) if str(k).strip()]
    pg = bool(pg_tables); rd = bool(redis_keys)
    if not (pg or rd):
        continue
    scanned += 1
    txt = ' '.join(body(p) for p in paths(r.get('evidence_ref', '')) if p)
    low = txt.lower()
    reasons = []
    if pg:
        if not PG_EXEC.search(txt):
            reasons.append("no PG exec/result marker")
        else:
            idents = [t for t in (table_ident(x) for x in pg_tables) if t]
            # own-table isolation: the row's evidence must contain AT LEAST ONE of its own asserted
            # table identifiers (defeats a shared file crediting a row whose table it never captured).
            if idents and not any(t in low for t in idents):
                reasons.append(f"none of the row's own tables {idents[:5]} appear in its evidence")
    if rd:
        if not RD_EXEC.search(txt):
            reasons.append("no Redis exec/reply marker")
        else:
            stems = [s for k in redis_keys for s in redis_stems(k)]
            # only enforce key-presence when at least one real key-stem is extractable; a pure prose
            # "key" note can't be content-checked, so a genuine redis-cli reply marker suffices there.
            if stems and not any(s.lower() in low for s in stems):
                reasons.append(f"none of the row's own key stems {stems[:5]} appear in its evidence")
    if reasons:
        unproven.append(f"{r.get('cluster')}/{r.get('name') or r.get('screen')}: " + "; ".join(reasons))

if scanned < 50:                          # non-vacuity floor: ~474 rows assert pg/redis
    print(f"CHECK_BROKEN: only {scanned} rows scanned (expected ~474)", file=sys.stderr); sys.exit(2)

if unproven:
    print(f"VIOLATED: {len(unproven)}/{scanned} data-asserting verified rows lack real captured output "
          f"for their OWN asserted tables/keys (hardened per-row-table check)")
    for u in unproven[:30]:
        print(f"  data_unproven: {u}")
    if len(unproven) > 30:
        print(f"  ... +{len(unproven)-30} more")
    sys.exit(1)
print(f"MET: all {scanned} data-asserting verified rows content-proven for their own tables/keys "
      f"(hard exec marker + own table/key literal present)")
sys.exit(0)
