import 'package:flutter_test/flutter_test.dart';
import 'package:term/src/headless_worker.dart';
import 'package:term/src/ui/transcript_view.dart';

// Token deltas are coalesced so a streaming headless worker rebuilds its
// transcript ~15×/s rather than once per token; every other event that changes
// what is shown still notifies immediately.
HeadlessEvent delta(String t) => parseHeadlessEvent({
      'type': 'stream_event',
      'event': {
        'delta': {'text': t}
      }
    });

void main() {
  testWidgets('a burst of deltas yields one coalesced notification',
      (tester) async {
    final m = TranscriptModel();
    // Enter the working state first so later deltas are pure text updates.
    m.ingest(delta('a'));
    var n = 0;
    m.addListener(() => n++);
    for (var i = 0; i < 50; i++) {
      m.ingest(delta('x'));
    }
    expect(n, 0, reason: 'deltas are held for the coalescing window');
    await tester.pump(TranscriptModel.deltaNotifyInterval);
    expect(n, 1);
    m.dispose();
  });

  testWidgets('the first delta (idle → working) notifies at once',
      (tester) async {
    final m = TranscriptModel();
    var n = 0;
    m.addListener(() => n++);
    m.ingest(delta('hello'));
    expect(n, 1);
    m.dispose();
  });

  testWidgets('a result flushes pending deltas immediately', (tester) async {
    final m = TranscriptModel();
    m.ingest(delta('a'));
    var n = 0;
    m.addListener(() => n++);
    m.ingest(delta('b'));
    m.ingest(parseHeadlessEvent({
      'type': 'result',
      'is_error': false,
      'total_cost_usd': 0.0,
      'result': 'ab',
    }));
    expect(n, 1, reason: 'the result notifies now and cancels the pending one');
    await tester.pump(TranscriptModel.deltaNotifyInterval * 2);
    expect(n, 1);
    m.dispose();
  });

  testWidgets('a rate-limit event with no state change does not notify',
      (tester) async {
    final m = TranscriptModel();
    m.ingest(delta('a'));
    await tester.pump(TranscriptModel.deltaNotifyInterval);
    var n = 0;
    m.addListener(() => n++);
    m.ingest(parseHeadlessEvent({'type': 'rate_limit_event'}));
    expect(n, 0);
    m.dispose();
  });
}
