// wall.mjs — the XO WALL model (§9.7 "XO WALL"): up to ten XO (controller) panes
// as coloured tiles, a leader-chord switcher (1…9,0), `-` to switch back, `[`/`]`
// to cycle, a `callsign › pane` palette, per-ship nameplates, arm-drop-on-switch
// with a one-second flash, and the "XO has not reported yet" state. Pure logic;
// the DOM/xterm layer drives timers and rendering from these transition descriptors.

import { assignColour } from './colours.mjs';

/** Grid shape for the wall at a given viewport width (§9.7: 2×5 at ≥1600 px, one at
 *  a time on phone). Returns `{mode, cols, rows}`; `mode` is 'single' on phone. */
export function wallGrid(widthPx, count) {
  const n = Math.max(0, Math.min(count, 10));
  if (widthPx < 700) return { mode: 'single', cols: 1, rows: Math.max(1, n) };
  const cols = widthPx >= 1600 ? 5 : 2;
  const rows = n === 0 ? 0 : Math.ceil(n / cols);
  return { mode: 'grid', cols, rows };
}

/** `⌘K` / `Ctrl+Shift+K` palette match over `callsign › pane` (case-insensitive
 *  substring). Returns the matching panes in wall order. */
export function paletteMatch(query, panes) {
  const q = String(query || '').trim().toLowerCase();
  if (!q) return [...panes];
  return panes.filter((p) => `${p.callsign} › ${p.paneId}`.toLowerCase().includes(q));
}

export class WallModel {
  /** `panes`: ordered `{shipId, callsign, paneId, login, host, hasReported, colour?}`. */
  constructor(panes = []) {
    this.panes = panes.map((p, i) => ({ ...p, colour: p.colour || assignColour(i) }));
    this.selected = this.panes.length ? 0 : -1;
    this.previous = -1;
    this.armed = false;
  }

  get count() {
    return this.panes.length;
  }

  current() {
    return this.selected >= 0 ? this.panes[this.selected] : null;
  }

  /** Select index `i`. Records the previous selection, DROPS the arm (§9.7 arm-drop
   *  -on-switch), and returns a transition the caller animates (1-second flash). */
  select(i) {
    if (i < 0 || i >= this.count || i === this.selected) {
      return { ok: false, selected: this.selected, flashTarget: null, armDropped: false };
    }
    const armDropped = this.armed;
    this.previous = this.selected;
    this.selected = i;
    this.armed = false;
    return { ok: true, selected: i, previous: this.previous, flashTarget: i, armDropped };
  }

  /** `-` — swap back to the previously selected pane. */
  switchBack() {
    if (this.previous < 0) return { ok: false, selected: this.selected };
    return this.select(this.previous);
  }

  /** `[` (dir -1) / `]` (dir +1) — cycle with wraparound. */
  cycle(dir) {
    if (this.count === 0) return { ok: false, selected: -1 };
    const next = (this.selected + dir + this.count) % this.count;
    return this.select(next);
  }

  /** Leader chord digit: 1→pane 0 … 9→pane 8, 0→pane 9. */
  selectByDigit(digit) {
    const idx = digit === 0 ? 9 : digit - 1;
    return this.select(idx);
  }

  /** Arm the selected pane for control (`⌥⏎`). Dropped on the next switch. */
  arm() {
    if (this.selected < 0) return false;
    this.armed = true;
    return true;
  }

  /** Report state of a pane: a ship with a broker but no summary yet shows
   *  "XO has not reported yet" rather than a blank (§9.6). */
  reportState(pane) {
    return pane && pane.hasReported ? 'reported' : 'not-reported';
  }

  /** The nameplate model for the selected pane (§9.7: colour band + callsign +
   *  login@host, always the selected ship's colour). */
  nameplate() {
    const p = this.current();
    if (!p) return null;
    return {
      callsign: p.callsign,
      colour: p.colour,
      loginHost: p.login && p.host ? `${p.login}@${p.host}` : p.host || p.login || '',
      armed: this.armed,
      reportState: this.reportState(p),
      report:
        this.reportState(p) === 'not-reported' ? 'XO has not reported yet' : null,
    };
  }
}
