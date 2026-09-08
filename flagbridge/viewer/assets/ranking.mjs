// ranking — the FLEET card order for the console (§9.4.3 ATTENTION + §9.7 FLEET).
//
// A pure ES module: derive a ship's most-severe condition (0 highest → 3 info),
// then sort cards attention-first, then by summary age (staler surfaces), then
// nickname. The browser FLEET screen and `node --test` both import it; no DOM.
//
// The severity taxonomy is §9.4.3's, verbatim:
//   0  ship offline · broker offline · XO off · XO hung · unpaired
//   1  each operator item · each open -ask question · escalations · a worker in error
//   2  XO stalled · summary stale · usage >=90% · intent violated · worker stuck/permission
//   3  plan done & awaiting a new plan · new console paired · a human typing on a crew pane
//
// A ship carries whatever S5.2 populates; every field is optional and defaulted,
// so a half-known ship (only health + nickname) still ranks sensibly.

import { SILENT_WARN_MS } from './silence.mjs';

// A coarse duration for the RANKING REASON only (the card renders its own via fmtAge).
const fmtSilence = (ms) => (ms >= 3600000 ? `${Math.floor(ms / 3600000)}h` : `${Math.round(ms / 60000)}m`);
export const SEVERITY = { CRITICAL: 0, HIGH: 1, WARN: 2, INFO: 3, NONE: 99 };

/** Every triggered (severity, reason) for a ship — the ATTENTION detail. */
export function severityReasons(ship) {
  // Server-authoritative (F1): when the Rust console has computed this ship's ATTENTION
  // alerts (`fleet::attention_of`) and carried them on the card, use them verbatim — the
  // complete §9.4.3 set, including the signals the wall cannot see itself (operator items,
  // escalations, usage, intent). The client-side derivation below remains the FALLBACK for
  // an older server, or a unit test, that hands a ship without `alerts`, so a half-known
  // ship still ranks sensibly and this never double-counts a signal.
  if (Array.isArray(ship.alerts) && ship.alerts.length) {
    return ship.alerts
      .filter((a) => a && typeof a.severity === 'number')
      .map((a) => ({ severity: a.severity, reason: a.reason || a.kind || 'alert' }));
  }
  const r = [];
  const health = ship.health || {};
  const kind = health.kind;

  // --- severity 0 ---
  if (kind === 'LinkLost') r.push({ severity: 0, reason: 'ship offline' });
  if (kind === 'Unpaired') r.push({ severity: 0, reason: 'unpaired' });
  if (kind === 'Degraded' && health.brokerOffline) r.push({ severity: 0, reason: 'broker offline' });
  if (ship.xo === 'off') r.push({ severity: 0, reason: 'XO off' });
  if (ship.xo === 'hung') r.push({ severity: 0, reason: 'XO hung' });

  // --- severity 1 ---
  const operatorItems = ship.operatorItems || 0;
  if (operatorItems > 0) r.push({ severity: 1, reason: `${operatorItems} operator item(s)` });
  // OP-15: `openQuestions` is null when the console CANNOT READ the ship's inbox. `|| 0` would
  // rank that ship as if it had nothing pending — the reassuring reading of a fact we do not
  // have. An unreadable inbox is itself attention-worthy, so it ranks at the same severity as a
  // real open question, carrying the last figure we could stand behind when there is one.
  // EXPLICIT signals only: `openQuestionsKnown === false`, or an explicit `null` count (what the
  // server sends for "cannot read"). An ABSENT field keeps its old meaning — no questions —
  // so this cannot silently reinterpret a caller that never carried the field.
  const inboxUnknown = ship.openQuestionsKnown === false || ship.openQuestions === null;
  const openQuestions = typeof ship.openQuestions === 'number' ? ship.openQuestions : 0;
  if (inboxUnknown) {
    const last = typeof ship.openQuestionsLastKnown === 'number' ? ` (last known ${ship.openQuestionsLastKnown})` : '';
    r.push({ severity: 1, reason: `open questions unknown — inbox unreadable${last}` });
  } else if (openQuestions > 0) r.push({ severity: 1, reason: `${openQuestions} open question(s)` });
  if ((ship.escalations || 0) > 0) r.push({ severity: 1, reason: 'escalations' });
  if (countWorkers(ship, 'error') > 0) r.push({ severity: 1, reason: 'worker in error' });

  // --- severity 2 ---
  if (ship.xo === 'stalled') r.push({ severity: 2, reason: 'XO stalled' });
  if (ship.summaryStale) r.push({ severity: 2, reason: 'summary stale' });
  // A ship that has NEVER reported ranks with a stale summary once it has been silent past
  // one /tick cycle. Its link is healthy, so nothing else here fires for it — which is
  // precisely how one sat at the bottom of the wall looking fine for six hours (#389/#396).
  // EXPLICIT signals only, the same discipline as the inbox predicate above: `identified`
  // must be literally false AND `dockAgeMs` a real number. An absent field keeps its old
  // meaning, so this cannot re-rank a caller that never carried either.
  if (ship.identified === false && typeof ship.dockAgeMs === 'number' && ship.dockAgeMs >= SILENT_WARN_MS) {
    r.push({ severity: 2, reason: `docked ${fmtSilence(ship.dockAgeMs)} ago and has never reported` });
  }
  if ((ship.usagePct ?? 0) >= 90) r.push({ severity: 2, reason: 'usage >=90%' });
  if (ship.intentViolated) r.push({ severity: 2, reason: 'intent violated' });
  if (countWorkers(ship, 'stuck') + countWorkers(ship, 'permission') > 0)
    r.push({ severity: 2, reason: 'worker stuck / at a permission prompt' });

  // --- severity 3 (info) ---
  // the WIRE value is `plan-done` (hyphen; #327's xo enum off|busy|idle|stalled|hung|parked|operator|plan-done)
  if (ship.xo === 'plan-done' || ship.planDone) r.push({ severity: 3, reason: 'plan done, awaiting a new plan' });
  if (ship.newConsolePaired) r.push({ severity: 3, reason: 'new console paired' });
  if (countWorkers(ship, 'human_typing') > 0) r.push({ severity: 3, reason: 'human typing on a crew pane' });

  // Any explicit alerts the model already carries.
  for (const a of ship.alerts || []) {
    if (typeof a.severity === 'number') r.push({ severity: a.severity, reason: a.kind || 'alert' });
  }
  return r;
}

function countWorkers(ship, state) {
  return (ship.workers || []).filter((w) => w && w.state === state).length;
}

/** The most-severe condition for a ship (0 highest). SEVERITY.NONE if nothing. */
export function deriveSeverity(ship) {
  const reasons = severityReasons(ship);
  if (reasons.length === 0) return SEVERITY.NONE;
  return reasons.reduce((min, x) => Math.min(min, x.severity), SEVERITY.NONE);
}

/** Card order: attention-first (severity asc), then summary age (staler first),
 *  then nickname (asc). Total and stable-ish; ties fall through to nickname. */
export function compareCards(a, b) {
  const sa = deriveSeverity(a);
  const sb = deriveSeverity(b);
  if (sa !== sb) return sa - sb; // 0 (critical) sorts before 3 (info) before NONE
  const ageA = a.summaryAgeMs ?? -1;
  const ageB = b.summaryAgeMs ?? -1;
  if (ageA !== ageB) return ageB - ageA; // older summary first (more noteworthy)
  return String(a.nickname || '').localeCompare(String(b.nickname || ''));
}

/** Return a new array of ships in FLEET card order. Does not mutate the input. */
export function rankFleet(ships) {
  return [...ships].sort(compareCards);
}
