/// Serializes rows of an xterm.dart Terminal to plain text. One line per row.
///
/// Two entry points:
///   - [serializeViewport] — just the visible viewport (what's on screen).
///   - [serializeRecent]   — the visible viewport PLUS as much preceding
///     scrollback as needed to reach `maxLines` total rows. This is what the
///     term ships to the broker so the MCP `read_screen` scraper can hand the
///     controller real history (≥ ~200 lines) rather than only the ~30-50 rows
///     that happen to be on screen once the terminal is pane-sized again.
///     Meaningful now that panes run Claude Code under the `tui: default`
///     renderer, whose NORMAL buffer accumulates scrollback in xterm.dart — the
///     old `fullscreen`/alt-screen buffer had none, so there was nothing above
///     the viewport to serialize.
///
/// Cell semantics in xterm.dart:
///   - cp != 0, width >= 1 → printable char (or styled space cp=0x20)
///   - cp == 0, width == 0 → untouched cell, paint a literal space
///   - cp != 0, width == 0 → continuation cell of a wide char; skip (the
///     preceding cell already covered both columns)
///   - cp == 0, width >= 1 → unusual (a "blank" with style); paint a space
///
/// Styled-background cells in Claude's banner often have cp == 0 width == 0;
/// without the explicit space we drop the visual gap and the controller
/// reads `ClaudeCodev2.1.138` instead of `Claude Code v2.1.138`.
library;

import 'package:xterm/xterm.dart';

String serializeViewport(Terminal terminal) {
  final buffer = terminal.buffer;
  final firstRow = buffer.absoluteCursorY - buffer.cursorY;
  return _serializeRows(terminal, firstRow, firstRow + terminal.viewHeight);
}

/// Serialize the last [maxLines] rows ending at the bottom of the current
/// viewport — i.e. the viewport plus as much preceding scrollback as needed to
/// reach [maxLines] rows (fewer early in a session, or on a renderer with no
/// scrollback). Trailing blank lines are trimmed.
String serializeRecent(Terminal terminal, {int maxLines = 200}) {
  final buffer = terminal.buffer;
  final bottom = buffer.absoluteCursorY - buffer.cursorY + terminal.viewHeight;
  final top = bottom - maxLines;
  return _serializeRows(terminal, top < 0 ? 0 : top, bottom);
}

/// Serialize buffer rows in the half-open range [from, to), painting a space
/// for blank / styled-blank cells so word boundaries survive, and trimming
/// trailing blank lines. Rows outside the buffer emit an empty line.
String _serializeRows(Terminal terminal, int from, int to) {
  final buffer = terminal.buffer;
  final width = terminal.viewWidth;
  final out = StringBuffer();

  for (var lineIdx = from; lineIdx < to; lineIdx++) {
    if (lineIdx < 0 || lineIdx >= buffer.lines.length) {
      out.writeln();
      continue;
    }
    final line = buffer.lines[lineIdx];
    final sb = StringBuffer();
    for (var col = 0; col < width; col++) {
      final cp = line.getCodePoint(col);
      final cellWidth = line.getWidth(col);
      // Continuation of a previous wide char — already represented.
      if (cp != 0 && cellWidth == 0) continue;
      // Empty or styled-blank cell — emit a space so word boundaries survive.
      if (cp == 0) {
        sb.write(' ');
      } else {
        sb.writeCharCode(cp);
      }
    }
    out.writeln(sb.toString().trimRight());
  }

  final lines = out.toString().split('\n');
  while (lines.length > 1 && lines.last.isEmpty) {
    lines.removeLast();
  }
  return lines.join('\n');
}
