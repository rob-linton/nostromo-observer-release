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
      if (cp != 0 && cellWidth == 0) continue;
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
