import 'package:flutter_test/flutter_test.dart';
import 'package:xterm/xterm.dart';
import 'package:term/src/ansi_sanitize.dart';

String san(String s) => sanitizeXtermAnsi(s).$1;
String carry(String s) => sanitizeXtermAnsi(s).$2;

void main() {
  group('sanitizeXtermAnsi — drop mis-parsed private-marker SGR', () {
    test('ESC[>4;2m (modifyOtherKeys) is dropped', () {
      expect(san('a\x1b[>4;2mb'), 'ab');
    });
    test('other private-prefix + m finals dropped (< = ? )', () {
      expect(san('\x1b[<1mX'), 'X');
      expect(san('\x1b[=0mX'), 'X');
      expect(san('\x1b[?1mX'), 'X');
    });
    test('private-prefix with NON-m final is preserved', () {
      // bracketed paste, kitty keyboard, etc. must survive untouched
      expect(san('\x1b[?2004hX'), '\x1b[?2004hX');
      expect(san('\x1b[>1uX'), '\x1b[>1uX');
    });
  });

  group('sanitizeXtermAnsi — SGR 22 also clears bold', () {
    test('bare ESC[22m gains a 21', () {
      expect(san('\x1b[22m'), '\x1b[21;22m');
    });
    test('multi-param containing 22 gains 21', () {
      expect(san('\x1b[1;22m'), '\x1b[21;1;22m');
    });
    test('already has 21 → untouched', () {
      expect(san('\x1b[21;22m'), '\x1b[21;22m');
    });
    test('SGR without 22 untouched', () {
      expect(san('\x1b[1m'), '\x1b[1m');
      expect(san('\x1b[0m'), '\x1b[0m');
      expect(san('\x1b[38;2;136;136;136m'), '\x1b[38;2;136;136;136m');
    });
    test('genuine underline SGR 4 is preserved (not dropped)', () {
      expect(san('\x1b[4mX\x1b[24mY'), '\x1b[4mX\x1b[24mY');
    });
    test('empty params (reset) preserved', () {
      expect(san('\x1b[m'), '\x1b[m');
    });
  });

  group('sanitizeXtermAnsi — passthrough & fast path', () {
    test('plain text unchanged', () {
      expect(san('hello world'), 'hello world');
      expect(carry('hello world'), '');
    });
    test('cursor moves and erases untouched', () {
      expect(san('\x1b[2B\x1b[7G\x1b[Ktext'), '\x1b[2B\x1b[7G\x1b[Ktext');
    });
  });

  group('sanitizeXtermAnsi — split sequences carry across calls', () {
    test('CSI split mid-sequence is held then completed', () {
      final r1 = sanitizeXtermAnsi('foo\x1b[>4');
      expect(r1.$1, 'foo');
      expect(r1.$2, '\x1b[>4');
      final r2 = sanitizeXtermAnsi('${r1.$2};2mbar');
      expect(r2.$1, 'bar'); // the private-m sequence dropped
      expect(r2.$2, '');
    });
    test('lone trailing ESC is held', () {
      final r = sanitizeXtermAnsi('x\x1b');
      expect(r.$1, 'x');
      expect(r.$2, '\x1b');
    });
    test('over-long malformed partial is emitted, not lost', () {
      final long = '\x1b[${'9;' * 60}'; // no final byte, > 64 chars
      final r = sanitizeXtermAnsi(long);
      expect(r.$2, ''); // not carried
      expect(r.$1, long); // emitted as-is
    });
  });

  group('end-to-end: sanitized stream renders correctly in a Terminal', () {
    // Reproduces the real bug pattern captured from Claude Code's tui:default
    // output: a modifyOtherKeys handshake, then bold text closed with SGR 22,
    // then plain text.
    String flags(BufferLine l, int x) {
      final f = l.getAttributes(x);
      return 'u=${f & (1 << 3) != 0} b=${f & (1 << 0) != 0}';
    }

    test('no stuck underline; bold scoped to ESC[1m..ESC[22m', () {
      const stream =
          '\x1b[>4;2m' // handshake, must NOT set underline
          'A' //          plain
          '\x1b[1mB' //   bold on
          '\x1b[22mC'; //  normal intensity -> C must be plain
      final t = Terminal(maxLines: 100);
      t.resize(40, 5);
      t.write(san(stream));
      final l = t.buffer.lines[0];
      expect(flags(l, 0), 'u=false b=false', reason: 'A plain');
      expect(flags(l, 1), 'u=false b=true', reason: 'B bold');
      expect(flags(l, 2), 'u=false b=false', reason: 'C back to plain');
    });

    test('WITHOUT sanitize the bug is present (guards the fix)', () {
      const stream = '\x1b[>4;2mA\x1b[1mB\x1b[22mC';
      final t = Terminal(maxLines: 100);
      t.resize(40, 5);
      t.write(stream); // raw, unsanitized
      final l = t.buffer.lines[0];
      final f = l.getAttributes(0);
      expect(f & (1 << 3) != 0, isTrue, reason: 'raw: underline stuck on A');
    });
  });
}
