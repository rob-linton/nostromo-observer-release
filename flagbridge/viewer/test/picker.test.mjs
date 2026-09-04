// node --test for XO-pane input behaviour (§9.7, S6.3).

import test from 'node:test';
import assert from 'node:assert/strict';
import {
  ArmState,
  PickerMode,
  classifySend,
  clearBufferAvailable,
  suggestionNotice,
  fmtCountdown,
  ARM_WINDOW_MS,
} from '../assets/picker.mjs';

test('arm-to-type: VIEW → CONTROL for 5 min, expires', () => {
  const a = new ArmState();
  assert.equal(a.isArmed(0), false, 'dock is VIEW until armed');
  a.arm(0);
  assert.equal(a.isArmed(0), true);
  assert.equal(a.label(0), `✎ CONTROL ${fmtCountdown(ARM_WINDOW_MS)}`);
  assert.equal(a.isArmed(ARM_WINDOW_MS + 1), false, 'expires after the window');
});

test('typing into the XO needs a second arm + confirm', () => {
  const a = new ArmState();
  assert.equal(a.armXo(0).ok, false, 'cannot XO-arm while disarmed');
  a.arm(0);
  const r = a.armXo(0);
  assert.deepEqual(r, { ok: true, needsConfirm: true });
  assert.equal(a.state, 'xo-pending');
  assert.equal(a.confirmXo(0).ok, true);
  assert.equal(a.state, 'xo');
  assert.ok(a.label(0).startsWith('✎ XO'));
});

test('switching the dock target drops the arm and flashes 1 s', () => {
  const a = new ArmState();
  a.arm(0);
  const d = a.dropOnSwitch();
  assert.deepEqual(d, { armDropped: true, flash: true, flashMs: 1000 });
  assert.equal(a.isArmed(0), false);
});

test('double Ctrl-C locks the key for 10 s', () => {
  const a = new ArmState();
  a.noteCtrlC(1000);
  assert.equal(a.ctrlCLocked(2000), true, 'within 10 s, a second press would EXIT');
  assert.equal(a.ctrlCLocked(11001), false);
});

test('PICKER mode: digits only, Enter disabled until a digit was sent', () => {
  const p = new PickerMode();
  p.enter(3);
  assert.equal(p.canEnter(), false, 'Enter disabled until a digit');
  assert.equal(p.pressDigit(0).ok, false, 'no zero option');
  assert.equal(p.pressDigit(2).ok, true);
  assert.equal(p.canEnter(), true, 'a digit was sent');
  p.exit();
  assert.equal(p.canEnter(), true, 'no picker → line mode Enter allowed');
});

test('PICKER arrows move the highlighted row with wraparound', () => {
  const p = new PickerMode();
  p.enter(3);
  assert.equal(p.moveHighlight(-1), 2, 'wraps up from 0');
  assert.equal(p.moveHighlight(1), 0);
  assert.equal(p.moveHighlight(1), 1);
});

test('classifySend routes keys by picker state (§9.7)', () => {
  const p = new PickerMode();
  // No picker: line-based, y/n special.
  assert.equal(classifySend('Enter', p), 'line');
  assert.equal(classifySend('y', p), 'yn');
  assert.equal(classifySend('a', p), 'text');
  // Picker up: digits/arrows only; free text and premature Enter blocked.
  p.enter(2);
  assert.equal(classifySend('a', p), 'blocked');
  assert.equal(classifySend('Enter', p), 'blocked', 'Enter blocked before a digit');
  assert.equal(classifySend('3', p), 'digit');
  p.pressDigit(3);
  assert.equal(classifySend('Enter', p), 'enter', 'Enter allowed after a digit');
  assert.equal(classifySend('ArrowUp', p), 'arrow');
});

test('CLEAR BUFFER is gated on the S2.13 experiment; suggestion notice explains grey text', () => {
  assert.equal(clearBufferAvailable(false), false);
  assert.equal(clearBufferAvailable(true), true);
  assert.equal(suggestionNotice(false), null);
  assert.ok(suggestionNotice(true).includes('Claude Code suggestion'));
});
