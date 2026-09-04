/// Detect the `/effort ultracode` CONFIRMATION in a pane's pty output, so the
/// term's retrying inject can stop once it has actually landed instead of firing
/// all 3 attempts and re-confirming on screen three times (operator note
/// 2026-09-04).
library;

// A CSI/escape sequence: ESC [ ... final-byte.
final RegExp _ansi = RegExp(r'\x1b\[[0-9;?]*[ -/]*[@-~]');
final RegExp _ws = RegExp(r'\s+');

/// True if [text] (a rolling tail of recent pty output) shows the `/effort
/// ultracode` confirmation — NOT the typed echo `/effort ultracode`.
///
/// Ground-truthed from real controller pty bytes: claude's `tui: default`
/// renderer draws the confirmation with cursor-column-positioning escapes
/// (`\x1b[10G`, `\x1b[17G`, …) BETWEEN the words instead of spaces —
/// `Set\x1b[10Geffort\x1b[17Glevel\x1b[23Gto\x1b[26Gultracode`. So stripping the
/// escapes leaves the words CONCATENATED with no spaces ("…leveltoultracode").
/// We therefore strip escapes AND all whitespace, then match whitespace-free
/// phrases that appear only in the confirmation — never in the bare echo
/// (`/effort ultracode` → `/effortultracode`, which matches none of them).
bool ultracodeConfirmationSeen(String text) {
  final l = text.replaceAll(_ansi, '').replaceAll(_ws, '').toLowerCase();
  return l.contains('leveltoultracode') ||
      l.contains('thissessiononly') ||
      l.contains('workfloworchestration');
}
