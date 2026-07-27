/// Platform-aware modifiers for the term's APP-LEVEL shortcuts (new window,
/// pause, sidebar, hold, copy) — the ones handled by the Flutter shell rather
/// than forwarded to the pty.
///
/// macOS uses ⌘ (meta), which is free: the terminal never needs it, so ⌘T /
/// ⌘P / ⌘B / ⌘S / ⌘C can't collide with anything the pty wants.
///
/// Linux has no such free modifier. `meta` is the Super/Windows key, which the
/// window manager grabs before the app ever sees it (this is why ⌘T silently
/// did nothing on Linux). The available modifier is Control — but bare Ctrl
/// combos are exactly what a terminal must forward:
///
///   * **Ctrl+C is SIGINT** and must reach `claude`. It is also how the
///     orchestrator recovers a wedged pane (`send_control(C-c)`), so stealing
///     it for "copy" would break hang recovery — see CRITICAL DIRECTIVE #1.
///   * Ctrl+V (literal-next), Ctrl+S/Ctrl+P (flow control / readline) are all
///     meaningful inside the pty too.
///
/// So Linux uses **Ctrl+Shift**, which is the convention every mainstream
/// Linux terminal already follows (GNOME Terminal, Konsole, xfce4-terminal):
/// Ctrl+Shift+C copies, Ctrl+C still interrupts. Adding Shift makes the combo
/// unambiguous without taking anything away from the pty.
library;

import 'dart:io';

import 'package:flutter/services.dart';
import 'package:flutter/widgets.dart';

/// True when app shortcuts use ⌘; false when they use Ctrl+Shift.
final bool _useMeta = Platform.isMacOS;

/// A [ShortcutActivator] for an app-level shortcut on the host platform:
/// `⌘<key>` on macOS, `Ctrl+Shift+<key>` on Linux.
///
/// Deliberately [SingleActivator] rather than [LogicalKeySet]. A LogicalKeySet
/// matches only when the set of pressed logical keys equals the trigger set
/// exactly, which is fragile for Shift+letter combos — the logical key
/// reported for the letter can differ once Shift is held, so the sets never
/// compare equal and the shortcut silently never fires. SingleActivator
/// matches a trigger key plus modifier FLAGS, which is exactly the intent here.
/// `includeRepeats: false` because every one of these actions is a discrete
/// toggle or a window spawn — auto-repeat while the combo is held would open a
/// stack of windows (observed: a single injected Ctrl+Shift+T spawned two
/// terms) or flap a toggle.
ShortcutActivator appShortcut(LogicalKeyboardKey key) => _useMeta
    ? SingleActivator(key, meta: true, includeRepeats: false)
    : SingleActivator(key, control: true, shift: true, includeRepeats: false);

/// Display form of an app shortcut for the on-screen shortcut bar, e.g.
/// `appShortcutLabel('T')` -> `⌘T` on macOS, `Ctrl+Shift+T` on Linux.
String appShortcutLabel(String key) => _useMeta ? '⌘$key' : 'Ctrl+Shift+$key';

/// Whether the currently-pressed modifiers match this platform's app-shortcut
/// combo. Used by the raw key handler (which sees modifier state directly)
/// rather than the [LogicalKeySet]-based [Shortcuts] widget.
///
/// Both branches are exclusive — they require the OTHER modifiers to be absent
/// — so a pty-bound combo (plain Ctrl+C, Alt+…) is never swallowed.
bool isAppModifierPressed(HardwareKeyboard kb) {
  if (_useMeta) {
    return kb.isMetaPressed && !kb.isControlPressed && !kb.isAltPressed;
  }
  return kb.isControlPressed &&
      kb.isShiftPressed &&
      !kb.isMetaPressed &&
      !kb.isAltPressed;
}
