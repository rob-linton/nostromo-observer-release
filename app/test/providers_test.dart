import 'package:flutter_test/flutter_test.dart';
import 'package:session_observer/src/data/models/alert.dart';
import 'package:session_observer/src/data/models/session.dart';
import 'package:session_observer/src/data/models/session_state.dart';
import 'package:session_observer/src/data/models/ws_message.dart';

void main() {
  group('WsMessage.fromJson', () {
    test('parses snapshot', () {
      final m = WsMessage.fromJson({
        'type': 'snapshot',
        'sessions': [
          {
            'session_id': 's1',
            'cwd': '/tmp/p',
            'project_name': 'p',
            'started_at': 1.0,
            'last_event_at': 2.0,
            'last_event_id': 3,
            'last_prompts': [
              {'ts': 2.0, 'prompt': 'hi'},
            ],
          },
        ],
        'unack_alerts': [
          {
            'id': 1,
            'ts': 2.0,
            'session_id': 's1',
            'kind': 'waiting_input',
            'trigger_event_id': 3,
          },
        ],
        'high_water_id': 3,
      });
      expect(m, isA<WsSnapshot>());
      final snap = m as WsSnapshot;
      expect(snap.sessions, hasLength(1));
      expect(snap.sessions.first.lastPrompts.first.prompt, 'hi');
      expect(snap.highWaterId, 3);
      expect(snap.unackAlerts.first.kind, AlertKind.waitingInput);
    });

    test('parses state', () {
      final m =
          WsMessage.fromJson({'type': 'state', 'session_id': 's', 'state': 'waiting_input', 'since': 1.0});
      expect(m, isA<WsState>());
      expect((m as WsState).state, SessionState.waitingInput);
    });

    test('parses alert', () {
      final m = WsMessage.fromJson({
        'type': 'alert',
        'alert_id': 7,
        'session_id': 's',
        'kind': 'error',
        'ts': 10.0,
      });
      expect(m, isA<WsAlert>());
      expect((m as WsAlert).kind, AlertKind.error);
    });

    test('unknown type returns null', () {
      expect(WsMessage.fromJson({'type': 'bogus'}), isNull);
    });
  });

  group('Session.copyWith', () {
    test('prompts update preserves other fields', () {
      final s = Session(
        sessionId: 's',
        cwd: '/tmp',
        projectName: 'p',
        startedAt: 1,
        lastEventAt: 2,
        lastEventId: 3,
        state: SessionState.idle,
      );
      final s2 = s.copyWith(lastPrompts: const [SessionPrompt(ts: 4.0, prompt: 'hi')]);
      expect(s2.sessionId, 's');
      expect(s2.lastPrompts, hasLength(1));
      expect(s2.state, SessionState.idle);
    });
  });
}
