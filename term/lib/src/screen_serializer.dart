/// Serializes the visible viewport of an xterm.dart Terminal to plain text.
/// One line per terminal row.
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
  final height = terminal.viewHeight;
  final width = terminal.viewWidth;
  final firstRow = buffer.absoluteCursorY - buffer.cursorY;
  final out = StringBuffer();

  for (var row = 0; row < height; row++) {
    final lineIdx = firstRow + row;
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
