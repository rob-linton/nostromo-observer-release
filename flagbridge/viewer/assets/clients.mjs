// S11 CONNECTED CLIENTS — who is attached to a ship's bridge right now.
//
// Ported from the original nostromo bridge's `renderClients`
// (bridge/viewer/assets/app.js:348-364), which groups the viewers the ship's own fan-out
// reports **by IP**, counts duplicates as `×N`, and marks one group "(you)" by comparing
// `c.id === myClientId` — where `myClientId` came from the `whoami` frame the bridge sends
// first on every connection.
//
// The console could not do that until now. It never consumed either frame: `clients` fell
// into a `_ => {}` in server.rs's event loop and `whoami` was dropped in the adapter as
// carrying "no fleet-model event". So the bar rendered an approximation — this console,
// plus whichever consoles the pane roster happened to name — and said so in a comment.
// Both frames are in the frozen flag-wire v1 set, so reading them is not a wire change.
//
// The console is itself one of the rows: the bridge registers EVERY websocket connection,
// console or browser, in the same `clients` map. That is why `myClientId` is load-bearing
// rather than cosmetic — without it the console must either double-count itself (a
// synthetic "this console" row beside its real row) or mark the wrong row "(you)".
//
// Pure and side-effect free so it can be unit-tested without a DOM.

/** How a bar was derived, so the caller can be honest about which it is drawing. */
export const SOURCE = {
  /** The ship's own client list — real, live, complete. */
  SHIP: 'ship',
  /** The ship has not reported one (legacy bridge, or the link has never been up).
   *  Falls back to what the console can see for itself. Never presented as complete. */
  APPROXIMATE: 'approximate',
};

const nonEmpty = (v) => typeof v === 'string' && v.trim().length > 0;

/**
 * @param {object}   input
 * @param {Array=}   input.clients        the ship's `{id, ip, since_ms}` rows, or null/undefined
 * @param {number=}  input.myClientId     this console's id within `clients` (from `whoami`)
 * @param {Array=}   input.consoleLabels  console labels off the pane roster (`console_active_by`)
 * @returns {{source: string, youKnown: boolean, boxes: Array<{key, label, n, you, kind}>}}
 */
export function groupClients({ clients, myClientId, consoleLabels } = {}) {
  const labels = (consoleLabels || []).map(String).filter(nonEmpty);
  const rows = Array.isArray(clients) ? clients.filter((c) => c && nonEmpty(String(c.ip ?? ''))) : null;

  // No report from the ship. Do NOT render an empty bar as though nobody were attached —
  // this console demonstrably is. Fall back to what it can vouch for, flagged as partial.
  if (!rows || rows.length === 0) {
    const boxes = [{ key: 'self', label: 'this console', n: 1, you: true, kind: 'self' }];
    for (const g of groupLabels(labels)) boxes.push(g);
    return { source: SOURCE.APPROXIMATE, youKnown: true, boxes };
  }

  // The ship's real list, grouped exactly as the original bridge groups it.
  const byIp = new Map();
  for (const c of rows) {
    const ip = String(c.ip);
    const g = byIp.get(ip) || { key: ip, label: ip, n: 0, you: false, kind: 'client' };
    g.n += 1;
    // Strictly by id, and only when the ship told us our own id. A console that does not
    // know which row is itself must mark NONE — guessing "the one sharing my IP" is wrong
    // the moment two consoles run on one host, which is the normal case on a dev box.
    if (typeof myClientId === 'number' && c.id === myClientId) g.you = true;
    byIp.set(ip, g);
  }
  const boxes = [...byIp.values()];
  // Named consoles the roster attributes a pane to. There is no join key between a label
  // and an IP row, so they are additive evidence, never merged into one — the superset
  // part of "the console is a superset of the bridge", kept visibly distinct.
  for (const g of groupLabels(labels)) boxes.push(g);
  return {
    source: SOURCE.SHIP,
    youKnown: typeof myClientId === 'number',
    boxes,
  };
}

function groupLabels(labels) {
  const by = new Map();
  for (const l of labels) {
    const g = by.get(l) || { key: `label:${l}`, label: l, n: 0, you: false, kind: 'console' };
    g.n += 1;
    by.set(l, g);
  }
  return [...by.values()];
}
