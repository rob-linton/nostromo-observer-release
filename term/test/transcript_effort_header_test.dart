import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:term/src/headless_worker.dart';
import 'package:term/src/ui/transcript_view.dart';

// The worker window's top status line (TranscriptView header: model · effort ·
// turn · …) must show the worker's REAL effort: the reply to its opening
// `/effort current` turn, then every `/effort <level>` the XO relays.
HeadlessEvent result(String text) => parseHeadlessEvent({
      'type': 'result',
      'is_error': false,
      'total_cost_usd': 0.0,
      'result': text,
    });

void main() {
  test('the opening /effort current reply sets the header effort', () {
    final m = TranscriptModel()..setHeaderInfo(effort: 'xhigh');
    m.ingest(result('Current effort level: high (Comprehensive implementation)'));
    expect(m.effort, 'high');
    m.dispose();
  });

  test('a relayed /effort change updates it', () {
    final m = TranscriptModel()..setHeaderInfo(effort: 'xhigh');
    m.ingest(result('Set effort level to medium (this session only): …'));
    expect(m.effort, 'medium');
    m.ingest(result('Set effort level to max (this session only): …'));
    expect(m.effort, 'max');
    m.dispose();
  });

  test('an ordinary turn result leaves it unchanged', () {
    final m = TranscriptModel()..setHeaderInfo(effort: 'xhigh');
    m.ingest(result('Here is the refactor you asked for.'));
    expect(m.effort, 'xhigh');
    m.dispose();
  });

  testWidgets('the header renders the updated effort', (tester) async {
    final m = TranscriptModel()..setHeaderInfo(effort: 'xhigh');
    await tester.pumpWidget(MaterialApp(
        home: Scaffold(body: TranscriptView(model: m, label: 'w1'))));
    // Metrics line (no model reported yet): "<effort>  ·  turn N  ·  $…".
    expect(find.textContaining('xhigh  ·  turn 0'), findsOneWidget);
    m.ingest(result('Set effort level to low (this session only): …'));
    await tester.pump();
    expect(find.textContaining('low  ·  turn 1'), findsOneWidget);
    expect(find.textContaining('xhigh  ·  turn'), findsNothing);
    await tester.pumpWidget(const SizedBox());
    m.dispose();
  });
}
