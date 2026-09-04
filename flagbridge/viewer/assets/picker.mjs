// picker.mjs — XO-pane input behaviour (§9.7, S6.3): arm-to-type (⌥⏎ → CONTROL
// for 5 min; a second arm + confirm for the XO), arm-drop-on-switch with a
// one-second flash, the double-Ctrl-C exit lock, and PICKER mode (digits only,
// Enter disabled until a digit was sent, arrows move the highlighted row). Pure
// state machines the DOM/xterm layer drives; node --test covers them.

export const ARM_WINDOW_MS = 5 * 60 * 1000; // ⌥⏎ arms CONTROL for 5 minutes
export const CTRL_C_LOCK_MS = 10 * 1000; // after a Ctrl-C the key locks 10 s
const FLASH_MS = 1000; // the new target flashes for one second on switch

/** `m:ss` countdown for the nameplate (`✎ CONTROL 4:59`). */
export function fmtCountdown(ms) {
  const s = Math.max(0, Math.floor(ms / 1000));
  return `${Math.floor(s / 60)}:${String(s % 60).padStart(2, '0')}`;
}

/** The dock arm state for one XO pane. Disarmed by default (the dock is VIEW until
 *  armed); typing into the XO needs a second arm + a confirm (§9.7). */
export class ArmState {
  constructor() {
    this.state = 'view'; // view | control | xo-pending | xo
    this.expiresAt = 0;
    this.ctrlCLockUntil = 0;
  }

  /** ⌥⏎ — arm CONTROL for the crew for 5 minutes. */
  arm(nowMs) {
    this.state = 'control';
    this.expiresAt = nowMs + ARM_WINDOW_MS;
    return { state: this.state, expiresAt: this.expiresAt };
  }

  /** Second arm on the XO pane — enters a confirm-pending state (§9.7: a confirm
   *  that repeats the nameplate). Only reachable from an active CONTROL arm. */
  armXo(nowMs) {
    if (!this.isArmed(nowMs)) return { ok: false, reason: 'not-armed' };
    this.state = 'xo-pending';
    return { ok: true, needsConfirm: true };
  }

  /** The operator confirmed the XO arm — control extends into the XO pane. */
  confirmXo(nowMs) {
    if (this.state !== 'xo-pending') return { ok: false };
    this.state = 'xo';
    this.expiresAt = nowMs + ARM_WINDOW_MS;
    return { ok: true };
  }

  /** True while a CONTROL/XO arm is live and unexpired. */
  isArmed(nowMs) {
    return (this.state === 'control' || this.state === 'xo') && nowMs < this.expiresAt;
  }

  remainingMs(nowMs) {
    return Math.max(0, this.expiresAt - nowMs);
  }

  /** Switching the dock target drops the arm and flashes the new target 1 s. */
  dropOnSwitch() {
    const wasArmed = this.state !== 'view';
    this.state = 'view';
    this.expiresAt = 0;
    return { armDropped: wasArmed, flash: true, flashMs: FLASH_MS };
  }

  /** Note a Ctrl-C to a pane — the key locks for 10 s (§9.7: a second press would
   *  EXIT the session). */
  noteCtrlC(nowMs) {
    this.ctrlCLockUntil = nowMs + CTRL_C_LOCK_MS;
  }
  ctrlCLocked(nowMs) {
    return nowMs < this.ctrlCLockUntil;
  }

  /** The nameplate label for the current state (§9.7). */
  label(nowMs) {
    if (!this.isArmed(nowMs)) {
      if (this.state === 'xo-pending') return 'CONFIRM XO';
      return '🔒 VIEW';
    }
    const cd = fmtCountdown(this.remainingMs(nowMs));
    return this.state === 'xo' ? `✎ XO ${cd}` : `✎ CONTROL ${cd}`;
  }
}

/** PICKER mode: when the pty shows picker chrome, the XO input bar takes digits
 *  only, Enter is disabled until a digit was sent, and arrows move the highlighted
 *  row (which the confirm re-renders). */
export class PickerMode {
  constructor() {
    this.active = false;
    this.digitSent = false;
    this.highlight = 0;
    this.rows = 0;
  }

  enter(rows = 0) {
    this.active = true;
    this.digitSent = false;
    this.highlight = 0;
    this.rows = rows;
  }
  exit() {
    this.active = false;
    this.digitSent = false;
  }

  /** A digit 1–9 selects an option; records that a digit was sent (enables Enter). */
  pressDigit(d) {
    if (!this.active || !(d >= 1 && d <= 9)) return { ok: false };
    this.digitSent = true;
    return { ok: true, digit: d };
  }

  /** Arrows move the highlighted row (the confirm re-renders it); no send. */
  moveHighlight(dir) {
    if (!this.active || this.rows <= 0) return this.highlight;
    this.highlight = (this.highlight + dir + this.rows) % this.rows;
    return this.highlight;
  }

  /** Enter is disabled until a digit was sent while a picker is on screen. */
  canEnter() {
    return !this.active || this.digitSent;
  }
}

/** Classify a keystroke into how the console sends it (§9.7: line-based except
 *  picker digits, y/n, and arrows; Enter blocked in a picker until a digit sent). */
export function classifySend(char, picker) {
  const active = picker && picker.active;
  if (active) {
    if (/^[1-9]$/.test(char)) return 'digit';
    if (char === 'ArrowUp' || char === 'ArrowDown') return 'arrow';
    if (char === 'Enter') return picker.canEnter() ? 'enter' : 'blocked';
    return 'blocked'; // free text is not sent while a picker is up
  }
  if (char === 'y' || char === 'n') return 'yn';
  if (char === 'Enter') return 'line'; // line-based submit
  return 'text';
}

/** The CLEAR BUFFER control exists only if the S2.13 buffer-clearing experiment
 *  was positive (§9.7 / §9.9). Off by default until that research artifact lands. */
export function clearBufferAvailable(s213Positive) {
  return s213Positive === true;
}

/** Grey text in the XO input box is a Claude Code suggestion — the console can see
 *  the colour and says so (§9.7), so a suggestion is never mistaken for typed input. */
export function suggestionNotice(isGhostText) {
  return isGhostText ? 'grey text is a Claude Code suggestion, not typed input' : null;
}
