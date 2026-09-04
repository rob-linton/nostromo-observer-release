import 'package:flutter_test/flutter_test.dart';
import 'package:term/src/ultracode_detect.dart';

// The term's retrying `/effort ultracode` inject stops once this detector sees
// the CONFIRMATION on the pty — so a clean start shows one confirm, not three
// (operator note 2026-09-04). The confirmation is coloured, so the match must
// survive ANSI escapes interspersed between words, and must NOT fire on the bare
// typed echo `/effort ultracode`.
void main() {
  group('ultracodeConfirmationSeen', () {
    test('detects the plain confirmation line', () {
      expect(
        ultracodeConfirmationSeen(
            'Set effort level to ultracode (this session only): '
            'xhigh + dynamic workflow orchestration'),
        isTrue,
      );
    });

    test('detects the REAL tui:default cursor-positioned render', () {
      // Captured from live controller pty bytes: claude draws the confirmation
      // with cursor-column moves (\x1b[NNG) between words INSTEAD of spaces, so a
      // naive strip leaves "…leveltoultracode" with no spaces. This is the exact
      // shape that made the old space-based match miss and fire 3× on screen.
      const real =
          '\x1b[39mSet\x1b[10Geffort\x1b[17Glevel\x1b[23Gto\x1b[26Gultracode'
          '\x1b[39m\r\r\n';
      expect(ultracodeConfirmationSeen(real), isTrue);
    });

    test('detects the confirmation even with ANSI escapes between the words', () {
      const s = 'Set effort level to \x1b[1multracode\x1b[0m '
          '(\x1b[2mthis session only\x1b[0m): xhigh + dynamic '
          '\x1b[38;5;79mworkflow orchestration\x1b[0m';
      expect(ultracodeConfirmationSeen(s), isTrue);
    });

    test('does NOT fire on the typed echo alone', () {
      // What the term types — no confirmation yet — must not stop the retry.
      expect(ultracodeConfirmationSeen('❯ /effort ultracode'), isFalse);
      expect(ultracodeConfirmationSeen('/effort ultracode'), isFalse);
      // The REAL echo render also carries a cursor move; still must not match.
      expect(
        ultracodeConfirmationSeen(
            '\x1b[38;2;255;255;255m/effort\x1b[11G\x1b[39multracode\r'),
        isFalse,
      );
    });

    test('does not fire on unrelated output', () {
      expect(ultracodeConfirmationSeen('operator2@reviewnode · Opus 4.8 · xhigh'),
          isFalse);
      expect(ultracodeConfirmationSeen(''), isFalse);
    });

    test('matches within a larger rolling tail', () {
      const tail = 'some earlier output\r\n❯ /effort ultracode\r\n'
          '  Set effort level to ultracode (this session only): xhigh\r\n❯ ';
      expect(ultracodeConfirmationSeen(tail), isTrue);
    });
  });
}
