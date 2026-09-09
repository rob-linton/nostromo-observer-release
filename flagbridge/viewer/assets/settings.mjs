// settings.mjs — the SETTINGS model (§9.7 "SETTINGS", S6.4): per-ship (colour,
// nickname, order, FORGET, RE-PAIR, local READ-ONLY), console (global read-only,
// arm window, XO confirm, heartbeat, reduced motion, theme), and security
// (keychain, own TLS fingerprint, audit export, log-out-all). Pure model +
// validation; the DOM binds to it. node --test covers it.

// LCARS ("Star Trek") is the DEFAULT console theme (operator order 2026-09-06); crt / light /
// dark / graphite stay selectable and a persisted choice always wins over the default. `graphite`
// (added 2026-09-09) is a dark theme in the graphite brand palette — Graphite grounds, off-white/
// platinum text, ORANGE (#ff6600) highlights (brand accent 2, not the red accent 1).
export const THEMES = ['lcars', 'crt', 'light', 'dark', 'graphite'];
export const ARM_WINDOW_MIN = { min: 1, max: 60, default: 5 };

export function defaultConsoleSettings() {
  return {
    globalReadOnly: false,
    armWindowMin: ARM_WINDOW_MIN.default,
    xoConfirm: true, // the XO second-arm confirm
    heartbeat: true, // the [FLAG] heartbeat to fleet-inform
    reducedMotion: false, // the no-perpetual-animation lever
    theme: 'lcars',
    // the SHIP drill's live-terminal grid: operator-chosen column count (1–4), persisted like
    // the theme (the original bridge's COLS 1|2|3|4 control, restored 2026-09-06)
    termCols: 2,
    // ...and its ROW twin. A column count alone could never fix what the operator screenshotted:
    // with no row track the grid has ONE implicit row, so three tiles under a four-column choice
    // became three full-height strips rather than a grid.
    termRows: 2,
  };
}

export const TERM_COLS = { min: 1, max: 4, default: 2 };
export const TERM_ROWS = { min: 1, max: 4, default: 2 };

export class SettingsModel {
  constructor(state = {}) {
    this.console = { ...defaultConsoleSettings(), ...(state.console || {}) };
    // ships keyed by shipId, each {colour?, nickname?, order, readOnly}
    this.ships = new Map((state.ships || []).map((s) => [s.shipId, { readOnly: false, order: 0, ...s }]));
    this.security = state.security || {};
  }

  // ---- per-ship ----
  setColour(shipId, colour) {
    this._ship(shipId).colour = colour;
  }
  setNickname(shipId, nickname) {
    this._ship(shipId).nickname = nickname;
  }
  setReadOnly(shipId, readOnly) {
    this._ship(shipId).readOnly = !!readOnly;
  }
  /** FORGET deletes only the LOCAL record; the ship's own record is unaffected (§9.5). */
  forget(shipId) {
    this.ships.delete(shipId);
  }
  /** Move a ship to `newOrder`, renumbering the rest to keep a dense 0..n-1 order. */
  reorder(shipId, newOrder) {
    if (!this.ships.has(shipId)) return;
    const list = this.shipsOrdered();
    const from = list.findIndex((s) => s.shipId === shipId);
    const [moved] = list.splice(from, 1);
    const to = Math.max(0, Math.min(newOrder, list.length));
    list.splice(to, 0, moved);
    list.forEach((s, i) => (this.ships.get(s.shipId).order = i));
  }
  shipsOrdered() {
    return [...this.ships.entries()]
      .map(([shipId, v]) => ({ shipId, ...v }))
      .sort((a, b) => a.order - b.order || a.shipId.localeCompare(b.shipId));
  }
  _ship(shipId) {
    if (!this.ships.has(shipId)) this.ships.set(shipId, { readOnly: false, order: this.ships.size });
    return this.ships.get(shipId);
  }

  // ---- console ----
  toggle(key) {
    if (key in this.console && typeof this.console[key] === 'boolean') {
      this.console[key] = !this.console[key];
    }
    return this.console[key];
  }
  setArmWindow(min) {
    const v = Math.round(Number(min));
    if (!Number.isFinite(v) || v < ARM_WINDOW_MIN.min || v > ARM_WINDOW_MIN.max) {
      return { ok: false, reason: `arm window must be ${ARM_WINDOW_MIN.min}–${ARM_WINDOW_MIN.max} min` };
    }
    this.console.armWindowMin = v;
    return { ok: true };
  }
  setTheme(theme) {
    if (!THEMES.includes(theme)) return { ok: false, reason: 'unknown theme' };
    this.console.theme = theme;
    return { ok: true };
  }
  /** The drill's terminal-grid column count (1–4). */
  setTermCols(n) {
    const v = Math.round(Number(n));
    if (!Number.isFinite(v) || v < TERM_COLS.min || v > TERM_COLS.max) {
      return { ok: false, reason: `columns must be ${TERM_COLS.min}–${TERM_COLS.max}` };
    }
    this.console.termCols = v;
    return { ok: true };
  }

  /** The drill's terminal-grid ROW count (1–4). Twin of setTermCols, same clamp and same
   *  reject-leaves-it-alone contract, so the two halves of the grid shape behave identically. */
  setTermRows(n) {
    const v = Math.round(Number(n));
    if (!Number.isFinite(v) || v < TERM_ROWS.min || v > TERM_ROWS.max) {
      return { ok: false, reason: `rows must be ${TERM_ROWS.min}–${TERM_ROWS.max}` };
    }
    this.console.termRows = v;
    return { ok: true };
  }

  /** Serialise for persistence (ships as an array). */
  toJSON() {
    return { console: this.console, ships: this.shipsOrdered(), security: this.security };
  }
}
