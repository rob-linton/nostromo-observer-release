// Regression guard for the crew-pane HOLD (Ctrl+Shift+S / ⌘S) fix.
//
// BUG (operator-reported, Linux fleet): pressing Ctrl+Shift+S in a crew pane did
// NOT freeze console output. Root cause, established by DIRECTIVE #2 probing
// (see the deleted scroll_follow_probe / hold_key_repro throwaways in the PR
// history): the hold toggle was wired ONLY through the outer app-level Shortcuts
// widget (appShortcut(keyS) → _ToggleHoldIntent). With the TerminalView focused
// — the state in which the operator can type — a bare Ctrl+Shift+S did not
// reliably bubble out to that outer Shortcuts on the Linux fleet, so the toggle
// silently never fired. (In the flutter-tester harness the bubble DOES fire, so
// the failure is platform-specific and not reproducible here — hence this test
// guards the FIX's seam, not the platform quirk.)
//
// FIX: handle Ctrl+Shift+S inside TerminalView.onKeyEvent (_handleTerminalKeyEvent
// in main.dart) — the SAME seam the working copy shortcut uses. That seam is the
// FIRST handler xterm consults for any key it is about to process, so every key
// that reaches the pty provably passes through it first — making the toggle as
// reliable as typing itself, regardless of outer-Shortcuts bubbling.
//
// This test reconstructs the app's key-handling tree faithfully (outer
// Shortcuts + Actions + Focus(autofocus:true) wrapping the pane, matching
// main.dart ~2407/2474/2535) and asserts the seam behaviour:
//   * With the terminal focused, Ctrl+Shift+S reaches TerminalView.onKeyEvent
//     (the seam the fix relies on). RED-provable: if xterm ever consumed the
//     combo first, or the seam handler returned ignored (the pre-fix state),
//     seamToggles stays 0 and this fails.
//   * Handling it there CONSUMES the event, so the outer Shortcuts does NOT also
//     fire — no double toggle.
//   * A held combo (KeyRepeat) does NOT re-toggle (KeyDown-only, matching the
//     outer SingleActivator's includeRepeats:false).
import 'dart:io';

import 'package:flutter/material.dart';
import 'package:flutter/services.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:term/src/shortcuts.dart';
import 'package:xterm/xterm.dart';

class _HoldIntent extends Intent {
  const _HoldIntent();
}

/// Press the platform's app-shortcut hold combo (⌘S on macOS, Ctrl+Shift+S on
/// Linux), matching isAppModifierPressed / appShortcut.
Future<void> _pressHold(WidgetTester t) async {
  if (Platform.isMacOS) {
    await t.sendKeyDownEvent(LogicalKeyboardKey.metaLeft);
    await t.sendKeyEvent(LogicalKeyboardKey.keyS);
    await t.sendKeyUpEvent(LogicalKeyboardKey.metaLeft);
  } else {
    await t.sendKeyDownEvent(LogicalKeyboardKey.controlLeft);
    await t.sendKeyDownEvent(LogicalKeyboardKey.shiftLeft);
    await t.sendKeyEvent(LogicalKeyboardKey.keyS);
    await t.sendKeyUpEvent(LogicalKeyboardKey.shiftLeft);
    await t.sendKeyUpEvent(LogicalKeyboardKey.controlLeft);
  }
  await t.pump();
}

void main() {
  testWidgets('Ctrl+Shift+S/⌘S toggles hold at the TerminalView.onKeyEvent seam',
      (t) async {
    final term = Terminal(maxLines: 200);
    final termFocus = FocusNode();
    addTearDown(termFocus.dispose);
    var seamToggles = 0; // the fix: handled inside TerminalView.onKeyEvent
    var outerIntentFires = 0; // the pre-fix path: outer app-level Shortcuts
    var terminalSawPlainKey = false; // positive control: terminal has focus

    // Faithful replica of main.dart's key-handling seam. Mirrors the new keyS
    // branch of _handleTerminalKeyEvent exactly.
    KeyEventResult onKeyEvent(FocusNode fn, KeyEvent e) {
      if (e is! KeyDownEvent && e is! KeyRepeatEvent) {
        return KeyEventResult.ignored;
      }
      if (e is KeyDownEvent && e.logicalKey == LogicalKeyboardKey.keyX) {
        terminalSawPlainKey = true;
      }
      if (e is KeyDownEvent &&
          e.logicalKey == LogicalKeyboardKey.keyS &&
          isAppModifierPressed(HardwareKeyboard.instance)) {
        seamToggles++;
        return KeyEventResult.handled; // consume — no double toggle
      }
      return KeyEventResult.ignored;
    }

    await t.pumpWidget(MaterialApp(
      home: Shortcuts(
        // The app-level wiring that is KEPT as a fallback (main.dart ~2412).
        shortcuts: {appShortcut(LogicalKeyboardKey.keyS): const _HoldIntent()},
        child: Actions(
          actions: {
            _HoldIntent: CallbackAction<_HoldIntent>(onInvoke: (_) {
              outerIntentFires++;
              return null;
            }),
          },
          // Matches main.dart ~2474: a Focus(autofocus:true) wraps the pane, and
          // the TerminalView (below) ALSO autofocuses.
          child: Focus(
            autofocus: true,
            child: Scaffold(
              body: SizedBox(
                width: 600,
                height: 300,
                child: TerminalView(term,
                    autofocus: true, focusNode: termFocus, onKeyEvent: onKeyEvent),
              ),
            ),
          ),
        ),
      ),
    ));
    await t.pump();
    await t.pump(const Duration(seconds: 1)); // settle focus/ready

    // Operator clicks into the pane → terminal takes focus (typing works).
    // Focus via the node directly rather than tapping, so xterm's double-tap
    // gesture timer doesn't outlive the widget tree at teardown.
    termFocus.requestFocus();
    await t.pump();

    // Positive control: with the terminal focused, a plain key reaches its seam.
    await t.sendKeyEvent(LogicalKeyboardKey.keyX);
    await t.pump();
    expect(terminalSawPlainKey, isTrue,
        reason: 'terminal must have focus (typing works) for the fix to apply');

    // The fix: one press → exactly one toggle, delivered at the seam, consumed.
    await _pressHold(t);
    expect(seamToggles, 1,
        reason: 'Ctrl+Shift+S must reach TerminalView.onKeyEvent (the fix seam)');
    expect(outerIntentFires, 0,
        reason: 'handling at the seam must consume the event — no double toggle');

    // A held combo must not flap the toggle: a KeyRepeat of S does not re-toggle.
    if (Platform.isMacOS) {
      await t.sendKeyDownEvent(LogicalKeyboardKey.metaLeft);
    } else {
      await t.sendKeyDownEvent(LogicalKeyboardKey.controlLeft);
      await t.sendKeyDownEvent(LogicalKeyboardKey.shiftLeft);
    }
    await t.sendKeyDownEvent(LogicalKeyboardKey.keyS);
    await t.sendKeyRepeatEvent(LogicalKeyboardKey.keyS);
    await t.sendKeyRepeatEvent(LogicalKeyboardKey.keyS);
    await t.sendKeyUpEvent(LogicalKeyboardKey.keyS);
    if (Platform.isMacOS) {
      await t.sendKeyUpEvent(LogicalKeyboardKey.metaLeft);
    } else {
      await t.sendKeyUpEvent(LogicalKeyboardKey.shiftLeft);
      await t.sendKeyUpEvent(LogicalKeyboardKey.controlLeft);
    }
    await t.pump();
    expect(seamToggles, 2,
        reason: 'exactly one more toggle: the KeyDown counts, the KeyRepeats do not');
  });
}
