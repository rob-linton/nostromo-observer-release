#!/usr/bin/env node
if (typeof process !== "undefined" && process.env.NOSTROMO_LIVE_OPT_IN !== "1") {
  throw new Error("This helper can affect a running system. Review it in an isolated test account before setting NOSTROMO_LIVE_OPT_IN=1.");
}

// flagbridge-superset-routes — decide the Captain's standing directive by script:
// "the flag bridge must be a SUPERSET of the original nostromo bridge".
//
// The VIEWER half of that directive is already measured by the OP-13 group in
// bin/flagbridge-gate.mjs (capabilities S1-S15, driven through a real browser). This is the
// half that was never measured: the SERVED SURFACE — every route the original bridge gives
// an operator, and whether the flag bridge still gives them that capability.
//
// BOTH SIDES COME FROM CODE. `bridge/src/main.rs` and `flagbridge/src/server.rs` are parsed
// for their actual `.route(...)` registrations. No document is consulted: a doc describes
// what someone believed shipped, and resolving one doc against another is circular.
//
// WHY THIS IS NOT A PATH DIFF. The bridge is a SINGLE-harness console (`/api/panes`); the
// flag bridge is a FLEET console (`/api/ships/:id`). Their paths do not correspond, so a
// set-difference over path strings would report a dozen false gaps and be worse than no
// check. Containment is asserted on CAPABILITY, via an explicit mapping table.
//
// AND THE MAPPING TABLE IS NOT TRUSTED. Every mapping must cite EVIDENCE — a pattern that
// has to match in named flag-bridge source. If the evidence does not match, the mapping is
// VOID and the route reports MISSING. That is what stops this from becoming a table of
// assertions that launders a gap into a pass; a mapping I merely believe cannot make the
// check green. The matched evidence is printed for every row, so a tautological match
// (something matching itself, or matching a comment) is visible rather than hidden.
//
// NON-VACUITY TEETH. If either side enumerates fewer routes than its floor, the check FAILS
// LOUDLY instead of passing by comparing nothing — the "guard whose input dried up" class.
//
// Usage:  node bin/flagbridge-superset-routes.mjs [--json]
// Exit:   0 = superset holds · 1 = NOT a superset (named gaps) · 2 = VACUOUS (floors unmet)

import { readFileSync, existsSync, realpathSync } from 'node:fs';
import { createHash } from 'node:crypto';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';

const REPO = dirname(dirname(fileURLToPath(import.meta.url)));
// Overridable so the floors can be PROVEN to fire (point either side at a file with no
// routes and the check must go VACUOUS, not green) and so a selftest can starve it.
const BRIDGE = process.env.SUPERSET_BRIDGE_SRC || join(REPO, 'bridge/src/main.rs');
const FLAG = process.env.SUPERSET_FLAG_SRC || join(REPO, 'flagbridge/src/server.rs');

// Floors: the enumerator finding "nothing" must never read as "nothing is missing".
// Set below the counts measured on 2026-09-07 (bridge 17, flag 14) so ordinary additions
// do not trip them, but any collapse of the extractor does.
const BRIDGE_MIN = 14;
const FLAG_MIN = 11;

/** Extract `.route("<path>", <method>(<handler>))` from axum source.
 *  Handles a named handler AND an inline closure — `/healthz` is registered as
 *  `get(|| async { "ok" })`, and a handler-name-only regex silently drops it, which would
 *  have invented a missing route on the flag-bridge side. */
function extractRoutes(file) {
  if (!existsSync(file)) return { error: `not found: ${file}`, routes: [] };
  const src = readFileSync(file, 'utf8');
  const routes = [];
  const re = /\.route\(\s*"([^"]+)"\s*,\s*([a-z_]+)\s*\(/g;
  let m;
  while ((m = re.exec(src)) !== null) {
    const line = src.slice(0, m.index).split('\n').length;
    routes.push({ path: m[1], method: m[2], line, file: file.replace(REPO + '/', '') });
  }
  // De-duplicate by (method, path): a route registered in two routers (the bridge registers
  // /healthz twice) is ONE capability, and counting it twice would pad both the totals and
  // the floors with something an operator cannot use twice.
  const seen = new Set();
  const unique = routes.filter((r) => {
    const k = `${r.method} ${r.path}`;
    if (seen.has(k)) return false;
    seen.add(k);
    return true;
  });
  return { routes: unique, duplicates: routes.length - unique.length };
}

/** How each ORIGINAL-BRIDGE route is covered by the flag bridge.
 *  `flag`     the flag-bridge route that provides it (must exist in the extracted set)
 *  `why`      the operator-facing reason these are the same capability
 *  `evidence` [file, regex] that MUST match, or the mapping is void -> MISSING */
const MAPPINGS = {
  '/api/panes': {
    flag: '/api/ships/:id', why: 'per-ship detail carries the crew pane roster',
    evidence: ['flagbridge/src/server.rs', /crew_panes/],
  },
  '/api/panes/:id/control': {
    flag: '/api/ships/:id/control', why: 'same control verb, addressed per ship',
    evidence: ['flagbridge/src/server.rs', /api_ship_control/],
  },
  '/api/panes/:id/input': {
    flag: '/api/ships/:id/input', why: 'same input verb, addressed per ship',
    evidence: ['flagbridge/src/server.rs', /api_ship_input/],
  },
  '/api/panes/:id/scrollback': {
    flag: '/api/ships/:id/scrollback', why: 'same scrollback read, addressed per ship',
    evidence: ['flagbridge/src/server.rs', /api_ship_scrollback/],
  },
  '/ws': {
    flag: '/api/ships/:id/ws', why: 'live stream, per ship instead of one global fan-out',
    evidence: ['flagbridge/src/server.rs', /api_ship_ws/],
  },
  '/pair': {
    flag: '/api/dock', why: 'pairing a console to a harness == docking a ship',
    evidence: ['flagbridge/src/server.rs', /api_dock/],
  },
  '/api/summary': {
    flag: '/api/fleet', why: 'the harness summary, per ship, inside the fleet payload',
    evidence: ['flagbridge/src/server.rs', /insert\("summary"/],
  },
  '/api/pairing/clients/active': {
    flag: '/api/ships/:id', why: "the ship's attached-client list, surfaced on the ship card (S11)",
    evidence: ['flagbridge/src/server.rs', /insert\("clients"/],
  },
  '/api/identity': {
    flag: '/api/ships/:id', why: 'harness identity travels on the roster envelope',
    evidence: ['flagbridge/src/wire.rs', /identity:\s*Option<Box<Identity>>/],
  },
  '/api/usage': {
    flag: '/api/fleet', why: 'usage percentage is carried into the fleet model',
    evidence: ['flagbridge/src/fleet.rs', /pub usage_pct/],
  },
  '/api/slots': {
    flag: '/api/fleet', why: 'CLAIMED: slot inventory surfaced through the fleet payload',
    // The adapter FETCHES /api/slots from every ship (bridge_adapter.rs) and defines
    // SlotsView, but nothing carries it onward. This evidence deliberately requires the
    // data to reach a SERVED payload or the fleet model — not merely to be fetched —
    // because "we retrieve it" is not "an operator can see it".
    evidence: ['flagbridge/src/fleet.rs', /slots/],
  },
};

function fmt(list) { return list.length ? list.join(', ') : 'none'; }

function main() {
  const json = process.argv.includes('--json');
  const b = extractRoutes(BRIDGE);
  const f = extractRoutes(FLAG);
  const bridgeRoutes = b.routes;
  const flagRoutes = f.routes;
  const flagPaths = new Set(flagRoutes.map((r) => r.path));

  const out = { subject: { bridge: BRIDGE.replace(REPO + '/', ''), flagbridge: FLAG.replace(REPO + '/', '') },
                bridge_routes: bridgeRoutes.length, flagbridge_routes: flagRoutes.length,
                floors: { bridge: BRIDGE_MIN, flagbridge: FLAG_MIN },
                duplicate_registrations: { bridge: b.duplicates || 0, flagbridge: f.duplicates || 0 },
                covered: [], missing: [], new_surface: [] };

  // ---- non-vacuity FIRST: comparing nothing must never look like nothing missing --------
  const vac = [];
  // THE SUBJECT MUST BE TWO DIFFERENT THINGS. Measured 2026-09-07: pointing both sides at
  // the same file returned "SUPERSET, exit 0" — every route trivially covered itself. A
  // check that can pass by comparing a thing to itself is worse than no check, because the
  // green is indistinguishable from a real one. Assert distinctness by realpath AND by
  // content hash, so a copy of the file is caught as well as a second path to it.
  try {
    const rb = realpathSync(BRIDGE), rf = realpathSync(FLAG);
    const hb = createHash('sha256').update(readFileSync(BRIDGE)).digest('hex');
    const hf = createHash('sha256').update(readFileSync(FLAG)).digest('hex');
    out.subject.bridge_sha256 = hb.slice(0, 16);
    out.subject.flagbridge_sha256 = hf.slice(0, 16);
    if (rb === rf) vac.push(`both sides resolve to the SAME FILE (${rb}) — this would compare the bridge to itself and pass tautologically`);
    else if (hb === hf) vac.push(`the two sources are byte-identical (sha256 ${hb.slice(0, 16)}) — comparing a thing to a copy of itself proves nothing`);
  } catch (e) {
    vac.push(`cannot establish that the two subjects are distinct: ${e.message}`);
  }
  if (b.error) vac.push(`bridge source unreadable (${b.error})`);
  if (f.error) vac.push(`flagbridge source unreadable (${f.error})`);
  if (bridgeRoutes.length < BRIDGE_MIN) vac.push(`bridge enumerated ${bridgeRoutes.length} route(s), floor ${BRIDGE_MIN} — the extractor is broken, not the bridge`);
  if (flagRoutes.length < FLAG_MIN) vac.push(`flagbridge enumerated ${flagRoutes.length} route(s), floor ${FLAG_MIN} — the extractor is broken, not the console`);
  if (vac.length) {
    out.status = 'VACUOUS';
    out.vacuous_reason = vac;
    if (json) { console.log(JSON.stringify(out, null, 2)); } else {
      console.error('VACUOUS — this check measured nothing and therefore proves nothing:');
      for (const v of vac) console.error(`  ${v}`);
    }
    process.exit(2);
  }

  // ---- containment, capability by capability -------------------------------------------
  for (const r of bridgeRoutes) {
    if (flagPaths.has(r.path)) {
      out.covered.push({ bridge: `${r.method.toUpperCase()} ${r.path}`, by: `same route`, evidence: 'exact path present in flagbridge router' });
      continue;
    }
    const map = MAPPINGS[r.path];
    if (!map) {
      out.missing.push({ bridge: `${r.method.toUpperCase()} ${r.path}`, at: `${r.file}:${r.line}`, reason: 'no flag-bridge route and no declared mapping' });
      continue;
    }
    if (!flagPaths.has(map.flag)) {
      out.missing.push({ bridge: `${r.method.toUpperCase()} ${r.path}`, at: `${r.file}:${r.line}`,
                         reason: `mapped to ${map.flag}, which the flagbridge router does NOT register` });
      continue;
    }
    const [evFile, evRe] = map.evidence;
    const p = join(REPO, evFile);
    const src = existsSync(p) ? readFileSync(p, 'utf8') : '';
    const hit = src.match(evRe);
    if (!hit) {
      out.missing.push({ bridge: `${r.method.toUpperCase()} ${r.path}`, at: `${r.file}:${r.line}`,
                         reason: `mapping to ${map.flag} is VOID — required evidence ${evRe} not found in ${evFile}. ` +
                                 `The capability is claimed but not demonstrable: ${map.why}` });
      continue;
    }
    const lineNo = src.slice(0, hit.index).split('\n').length;
    out.covered.push({ bridge: `${r.method.toUpperCase()} ${r.path}`, by: map.flag,
                       evidence: `${evFile}:${lineNo} matched ${JSON.stringify(hit[0].slice(0, 60))}` });
  }

  // ---- the surplus: what the flag bridge adds (a superset should have some) -------------
  const mappedFlag = new Set(Object.values(MAPPINGS).map((m) => m.flag));
  const bridgePaths = new Set(bridgeRoutes.map((r) => r.path));
  for (const r of flagRoutes) {
    if (!bridgePaths.has(r.path) && !mappedFlag.has(r.path)) {
      out.new_surface.push({ flagbridge: `${r.method.toUpperCase()} ${r.path}`, at: `${r.file}:${r.line}` });
    }
  }

  out.status = out.missing.length === 0 ? 'SUPERSET' : 'NOT A SUPERSET';
  if (json) { console.log(JSON.stringify(out, null, 2)); process.exit(out.missing.length ? 1 : 0); }

  console.log(`SUPERSET CHECK — served surface, both sides read from code`);
  console.log(`  subject: ${out.subject.bridge} (${bridgeRoutes.length} routes) -> ${out.subject.flagbridge} (${flagRoutes.length} routes)`);
  console.log(`  floors:  bridge >= ${BRIDGE_MIN}, flagbridge >= ${FLAG_MIN}  [both met]`);
  console.log(`\nCOVERED (${out.covered.length}) — each with the evidence that matched:`);
  for (const c of out.covered) console.log(`  ok    ${c.bridge.padEnd(34)} <- ${String(c.by).padEnd(22)} ${c.evidence}`);
  console.log(`\nMISSING (${out.missing.length}) — capabilities the original bridge has and the flag bridge does not:`);
  if (!out.missing.length) console.log('  none');
  for (const m of out.missing) console.log(`  GAP   ${m.bridge.padEnd(34)} ${m.at}\n        ${m.reason}`);
  console.log(`\nNEW SURFACE (${out.new_surface.length}) — what the flag bridge adds beyond the bridge:`);
  for (const n of out.new_surface) console.log(`  new   ${n.flagbridge.padEnd(34)} ${n.at}`);
  console.log(`\nVERDICT: ${out.status}` + (out.missing.length ? ` — ${out.missing.length} capability gap(s) named above` : ''));
  process.exit(out.missing.length ? 1 : 0);
}

main();
