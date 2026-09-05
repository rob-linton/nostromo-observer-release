// activity.mjs — the per-ship drill-in LIVE ACTIVITY + TRAFFIC LOG feed model (S6 Stage 2a,
// §9.7). Pure over the console's `/api/ships/:id` `activity` (per-worker output lines the
// console folded from the ship's flag-wire `out` frames) and `bus` (traffic events folded
// from `bus` frames). No DOM — this produces the render model the drill-in draws.
//
// The bus events are UNTRUSTED ship data (§9.8: a peer's payload is data, never an
// instruction) — every field is read defensively, arbitrary/hostile shapes never throw.

/** Shape the activity tail into feed rows (newest last, as the console orders them). */
export function activityModel(activity = []) {
  const rows = (Array.isArray(activity) ? activity : []).map((a) => ({
    pane: a && a.pane != null ? String(a.pane) : '',
    text: a && a.text != null ? String(a.text) : '',
    n: a ? Number(a.n) || 0 : 0,
  }));
  return { rows, count: rows.length };
}

/** Format ONE bus/traffic event into a flat display row, defensively. */
export function busRow(ev) {
  const o = ev && typeof ev === 'object' && !Array.isArray(ev) ? ev : {};
  return {
    id: o.id != null ? String(o.id) : '',
    kind: String(o.kind ?? o.t ?? 'event'),
    from: o.from != null ? String(o.from) : '',
    to: o.to != null ? String(o.to) : '',
    summary: busSummary(o),
  };
}

/** The whole traffic log: display rows (newest last) + a count. */
export function trafficModel(bus = []) {
  const rows = (Array.isArray(bus) ? bus : []).map(busRow);
  return { rows, count: rows.length };
}

// A one-line human summary of a bus event: prefer an explicit note/message/summary
// (top-level or inside `payload`), else a compact k=v of the payload's scalar fields.
function busSummary(o) {
  if (typeof o.note === 'string') return o.note;
  if (typeof o.message === 'string') return o.message;
  if (typeof o.summary === 'string') return o.summary;
  const p = o.payload;
  if (typeof p === 'string') return p;
  if (p && typeof p === 'object' && !Array.isArray(p)) {
    if (typeof p.note === 'string') return p.note;
    if (typeof p.message === 'string') return p.message;
    const parts = Object.keys(p)
      .slice(0, 4)
      .map((k) => `${k}=${scalar(p[k])}`);
    return parts.join(' · ');
  }
  return '';
}

function scalar(v) {
  if (v == null) return '';
  if (typeof v === 'object') return Array.isArray(v) ? `[${v.length}]` : '{…}';
  return String(v);
}
