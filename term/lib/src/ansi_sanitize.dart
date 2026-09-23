/// Work around two escape-sequence parser bugs in xterm.dart 4.0.0 that Claude
/// Code's `tui: default` renderer triggers, before the bytes reach the embedded
/// [Terminal]. Both were confirmed from real captured pty output:
///
///  1. **Private-marker CSI ending in `m` is mis-parsed as SGR.** Claude emits
///     `ESC[>4;2m` (the "modifyOtherKeys" keyboard-protocol sequence, a CSI with
///     a `>` private prefix). xterm.dart's SGR handler ignores the prefix and
///     reads the params as SGR 4 (underline) + 2 (faint), turning underline ON in
///     the pen. Claude never sends SGR 24, so EVERY subsequent cell renders
///     underlined. Fix: drop private-prefixed (`<`, `=`, `>`, `?`) CSI sequences
///     whose final byte is `m` — these are never SGR.
///
///  2. **SGR 22 (normal intensity) doesn't clear bold.** SGR 22 means "bold OFF
///     and faint OFF", but xterm.dart's `case 22` only unsets faint. Bold set by
///     `ESC[1m` is therefore never cleared and bleeds onto everything. Fix: when a
///     real SGR carries `22` but not `21`, inject `21` (xterm.dart's `case 21`
///     unsets bold), so intensity is scoped correctly and genuine `ESC[1m`…
///     `ESC[22m` emphasis still renders bold only where intended.
///
/// Everything else passes through byte-for-byte. Only a trailing INCOMPLETE CSI
/// is held back (returned as `carry`) so a sequence split across writes is still
/// rewritten/dropped correctly; feed the carry back on the next call.
library;

const int _esc = 0x1b;

/// Result of [sanitizeXtermAnsi]: cleaned [output] to write now, and [carry] —
/// a trailing incomplete CSI to prepend to the next input.
typedef AnsiSanitizeResult = (String output, String carry);

/// Cap on a held-back partial CSI. A real SGR/CSI is short; anything longer is
/// malformed, so flush it rather than accumulate forever.
const int _maxCarry = 64;

AnsiSanitizeResult sanitizeXtermAnsi(String input) {
  // Fast path: no ESC at all → nothing to do.
  if (!input.contains('\x1b')) return (input, '');

  final out = StringBuffer();
  final len = input.length;
  var i = 0;

  while (i < len) {
    final c = input.codeUnitAt(i);
    if (c != _esc) {
      // Copy the whole run of plain text up to the next ESC in one write (this
      // runs on every terminal flush; per-character writes dominated its cost).
      final next = input.indexOf('\x1b', i);
      final end = next < 0 ? len : next;
      out.write(input.substring(i, end));
      i = end;
      continue;
    }

    // c == ESC. Is it a CSI (`ESC [`)? We only special-case CSI; every other
    // escape (OSC, charset, etc.) passes through and xterm buffers partials.
    if (i + 1 >= len) {
      // Lone trailing ESC — could become `ESC[` next chunk. Hold it.
      return (out.toString(), input.substring(i));
    }
    if (input.codeUnitAt(i + 1) != 0x5b /* [ */) {
      out.writeCharCode(c);
      i++;
      continue;
    }

    // Parse a CSI: ESC [ <prefix?> <params> <final>
    var j = i + 2;
    var hasPrefix = false;
    if (j < len) {
      final p = input.codeUnitAt(j);
      if (p == 0x3c || p == 0x3d || p == 0x3e || p == 0x3f) {
        // < = > ?
        hasPrefix = true;
        j++;
      }
    }
    final paramStart = j;
    while (j < len) {
      final p = input.codeUnitAt(j);
      // params: digits, ';', ':'
      if ((p >= 0x30 && p <= 0x39) || p == 0x3b || p == 0x3a) {
        j++;
      } else {
        break;
      }
    }
    if (j >= len) {
      // Incomplete CSI (no final byte yet). Hold it so the whole sequence can
      // be rewritten/dropped once it completes — unless it's implausibly long
      // (malformed), in which case emit it as-is rather than lose bytes.
      final partial = input.substring(i);
      if (partial.length <= _maxCarry) {
        return (out.toString(), partial);
      }
      out.write(partial);
      return (out.toString(), '');
    }
    final finalByte = input.codeUnitAt(j);
    final params = input.substring(paramStart, j);
    final seqEnd = j + 1; // exclusive

    if (finalByte == 0x6d /* m */) {
      if (hasPrefix) {
        // Bug 1: private-marker SGR-lookalike → drop entirely.
      } else {
        out.write(_fixIntensitySgr(params));
      }
    } else {
      // Any other CSI (cursor moves, erase, private modes, keyboard proto with
      // a non-`m` final, …) → pass through unchanged.
      out.write(input.substring(i, seqEnd));
    }
    i = seqEnd;
  }

  return (out.toString(), '');
}

/// Emit an SGR sequence, injecting `21` (bold-off) when `22` is present without
/// it so xterm.dart's `case 22` (faint-off only) is completed to a real normal-
/// intensity reset.
final RegExp _sgrParamSep = RegExp(r'[;:]');

String _fixIntensitySgr(String params) {
  if (params.isEmpty) return '\x1b[m'; // reset
  // Most SGRs carry no `22`; skip the split entirely for them.
  if (!params.contains('22')) return '\x1b[${params}m';
  final tokens = params.split(_sgrParamSep);
  if (tokens.contains('22') && !tokens.contains('21')) {
    return '\x1b[21;${params}m';
  }
  return '\x1b[${params}m';
}
