import 'package:flutter_test/flutter_test.dart';
import 'package:xterm/xterm.dart';
import 'package:term/src/screen_serializer.dart';

/// Build a terminal `cols`×`rows` and write `count` numbered lines L00..L(n-1),
/// so rows beyond the viewport spill into scrollback.
Terminal _fill({int cols = 40, int rows = 5, int count = 20}) {
  final t = Terminal(maxLines: 1000);
  t.resize(cols, rows);
  final lines = List.generate(count, (i) => 'L${i.toString().padLeft(2, '0')}');
  t.write(lines.join('\r\n'));
  return t;
}

void main() {
  group('serializeViewport', () {
    test('returns only the visible rows (the tail of the buffer)', () {
      final t = _fill(rows: 5, count: 20);
      final lines = serializeViewport(t).split('\n');
      expect(lines.length, 5); // exactly viewHeight rows
      expect(lines.last, 'L19'); // newest line at the bottom
      expect(lines.first, 'L15'); // 5-row viewport = L15..L19
      expect(serializeViewport(t).contains('L14'), isFalse);
    });
  });

  group('serializeRecent', () {
    test('extends the viewport upward into scrollback up to maxLines', () {
      final t = _fill(rows: 5, count: 20);
      final lines = serializeRecent(t, maxLines: 10).split('\n');
      expect(lines.length, 10);
      expect(lines.last, 'L19'); // still anchored at the bottom
      expect(lines.first, 'L10'); // 10 rows back from the bottom
      expect(lines.contains('L15'), isTrue); // the on-screen rows are included
      expect(serializeRecent(t, maxLines: 10).contains('L09'), isFalse);
    });

    test('clamps to the available history when maxLines exceeds it', () {
      final t = _fill(rows: 5, count: 20);
      final lines = serializeRecent(t, maxLines: 1000).split('\n');
      expect(lines.length, 20); // only 20 lines exist
      expect(lines.first, 'L00');
      expect(lines.last, 'L19');
    });

    test('never returns fewer lines than the plain viewport', () {
      final t = _fill(rows: 5, count: 20);
      final viewport = serializeViewport(t).split('\n').length;
      final recent = serializeRecent(t, maxLines: 200).split('\n').length;
      expect(recent, greaterThanOrEqualTo(viewport));
    });
  });
}
