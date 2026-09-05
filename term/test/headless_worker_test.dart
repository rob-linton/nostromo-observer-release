import 'package:flutter_test/flutter_test.dart';
import 'package:term/src/headless_worker.dart';

// Parser tests against REAL claude 2.1.259 captured shapes (Phase C PoC) —
// mirrors the broker's Rust parser tests so both halves agree on the wire.
void main() {
  test('parses system/init', () {
    final e = parseHeadlessEvent({
      'type': 'system',
      'subtype': 'init',
      'session_id': '9cd7c6f7-bfbf-49a1-acd3-217dd6a6b17f',
      'model': 'claude-opus-4-8',
      'permissionMode': 'bypassPermissions',
      'tools': ['Bash', 'Read'],
    });
    expect(e, isA<HeadlessInit>());
    e as HeadlessInit;
    expect(e.sessionId, '9cd7c6f7-bfbf-49a1-acd3-217dd6a6b17f');
    expect(e.model, 'claude-opus-4-8');
    expect(e.permissionMode, 'bypassPermissions');
  });

  test('parses assistant text + tool_use names AND input args', () {
    final e = parseHeadlessEvent({
      'type': 'assistant',
      'message': {
        'content': [
          {'type': 'text', 'text': 'PONG'},
          {
            'type': 'tool_use',
            'name': 'Bash',
            'input': {'command': 'cargo test', 'description': 'run tests'},
          },
          {
            'type': 'tool_use',
            'name': 'Edit',
            'input': {'file_path': '/tmp/x.rs', 'old_string': 'a', 'new_string': 'b'},
          },
        ]
      }
    });
    expect(e, isA<HeadlessAssistant>());
    e as HeadlessAssistant;
    expect(e.text, 'PONG');
    expect(e.toolUses.length, 2);
    // Names survive…
    expect(e.toolUses.map((t) => t.name), ['Bash', 'Edit']);
    // …and so does the INPUT (the GAP-1 fix — non-vacuous: assert the actual args).
    expect(e.toolUses[0].input['command'], 'cargo test');
    expect(e.toolUses[0].input['description'], 'run tests');
    expect(e.toolUses[1].input['file_path'], '/tmp/x.rs');
    expect(e.toolUses[1].input['new_string'], 'b');
  });

  test('tool_use with a missing/malformed input degrades to an empty map', () {
    final e = parseHeadlessEvent({
      'type': 'assistant',
      'message': {
        'content': [
          {'type': 'tool_use', 'name': 'Read'}, // no input key
        ]
      }
    }) as HeadlessAssistant;
    expect(e.toolUses.single.name, 'Read');
    expect(e.toolUses.single.input, isEmpty);
  });

  test('assistant content may be a bare string', () {
    final e = parseHeadlessEvent({
      'type': 'assistant',
      'message': {'content': 'hi there'}
    });
    expect(e, isA<HeadlessAssistant>());
    expect((e as HeadlessAssistant).text, 'hi there');
    expect(e.toolUses, isEmpty);
  });

  test('result is the turn-end signal', () {
    final e = parseHeadlessEvent({
      'type': 'result',
      'subtype': 'success',
      'is_error': false,
      'result': 'PONG',
      'total_cost_usd': 0.087962,
      'session_id': '5bd032e4',
    });
    expect(e, isA<HeadlessResult>());
    e as HeadlessResult;
    expect(e.isError, false);
    expect(e.result, 'PONG');
    expect(e.costUsd, closeTo(0.087962, 1e-9));
  });

  test('delta, rate_limit_event, and unknown types', () {
    final d = parseHeadlessEvent({
      'type': 'stream_event',
      'event': {
        'type': 'content_block_delta',
        'delta': {'type': 'text_delta', 'text': 'Hel'}
      }
    });
    expect(d, isA<HeadlessDelta>());
    expect((d as HeadlessDelta).text, 'Hel');

    // The undocumented type the live capture surfaced.
    final rl = parseHeadlessEvent({
      'type': 'rate_limit_event',
      'rate_limit_info': {'rateLimitType': 'five_hour'}
    });
    expect(rl, isA<HeadlessRateLimit>());

    // An unknown future type must fall through, not throw or drop.
    final u = parseHeadlessEvent({'type': 'some_future_thing', 'x': 1});
    expect(u, isA<HeadlessOther>());
    expect((u as HeadlessOther).kind, 'some_future_thing');
  });
}
