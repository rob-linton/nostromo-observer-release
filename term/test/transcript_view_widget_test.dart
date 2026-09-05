// Both-halves verification for the headless transcript UX fix:
//   GAP 1 — a tool card shows its INPUT (a Bash card renders its command).
//   GAP 2 — an injected/operator prompt renders as its own `↦ TURN` card.
// Widget-level (deterministic, permanent regression test) per the repo's
// integration-over-Chrome-MCP testing doctrine.
import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';

import 'package:term/src/headless_worker.dart';
import 'package:term/src/ui/transcript_view.dart';

Future<void> _pump(WidgetTester t, TranscriptModel m) async {
  await t.pumpWidget(MaterialApp(
    home: Scaffold(body: TranscriptView(model: m, label: 'w1')),
  ));
  await t.pump();
}

void main() {
  testWidgets('GAP 1: a Bash tool card shows its command inline', (t) async {
    final m = TranscriptModel();
    m.ingest(parseHeadlessEvent({
      'type': 'assistant',
      'message': {
        'content': [
          {
            'type': 'tool_use',
            'name': 'Bash',
            'input': {'command': 'cargo test --quiet', 'description': 'run tests'},
          },
        ]
      }
    }));
    await _pump(t, m);
    // The ⚙ header AND the command preview are both visible without expanding.
    expect(find.textContaining('⚙ Bash'), findsOneWidget);
    expect(find.textContaining('cargo test --quiet'), findsOneWidget);
  });

  testWidgets('GAP 1: an unknown tool shows its input key=value', (t) async {
    final m = TranscriptModel();
    m.ingest(parseHeadlessEvent({
      'type': 'assistant',
      'message': {
        'content': [
          {
            'type': 'tool_use',
            'name': 'Frobnicate',
            'input': {'widget': 'sprocket'},
          },
        ]
      }
    }));
    await _pump(t, m);
    expect(find.textContaining('⚙ Frobnicate'), findsOneWidget);
    expect(find.textContaining('widget=sprocket'), findsOneWidget);
  });

  testWidgets('GAP 2: an injected prompt renders as its own TURN card',
      (t) async {
    final m = TranscriptModel();
    m.noteTurnSent('[orchestrator] continue: land the green PR');
    await _pump(t, m);
    expect(find.text('↦ TURN'), findsOneWidget);
    expect(find.textContaining('land the green PR'), findsOneWidget);
    // …and the bootstrap injects show honestly too.
    m.noteTurnSent('/effort ultracode');
    await t.pump();
    expect(find.textContaining('/effort ultracode'), findsOneWidget);
  });

  testWidgets('GAP 2: an empty prompt does not create a card', (t) async {
    final m = TranscriptModel();
    m.noteTurnSent('   ');
    await _pump(t, m);
    expect(find.text('↦ TURN'), findsNothing);
  });
}
