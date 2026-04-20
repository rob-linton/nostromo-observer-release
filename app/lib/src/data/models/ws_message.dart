import 'alert.dart';
import 'event.dart';
import 'session.dart';
import 'session_state.dart';

sealed class WsMessage {
  const WsMessage();

  static WsMessage? fromJson(Map<String, dynamic> j) {
    switch (j['type']) {
      case 'snapshot':
        final sessions = (j['sessions'] as List? ?? [])
            .cast<Map<String, dynamic>>()
            .map(Session.fromJson)
            .toList();
        final unack = (j['unack_alerts'] as List? ?? [])
            .cast<Map<String, dynamic>>()
            .map(Alert.fromJson)
            .toList();
        return WsSnapshot(
          sessions: sessions,
          unackAlerts: unack,
          highWaterId: (j['high_water_id'] as num?)?.toInt() ?? 0,
        );
      case 'event':
        return WsEvent(
          sessionId: j['session_id'] as String,
          event: Event.fromJson(j['event'] as Map<String, dynamic>),
        );
      case 'state':
        return WsState(
          sessionId: j['session_id'] as String,
          state: SessionState.fromWire(j['state'] as String),
          since: (j['since'] as num?)?.toDouble() ?? 0.0,
        );
      case 'prompt':
        return WsPrompt(
          sessionId: j['session_id'] as String,
          prompt: j['prompt'] as String? ?? '',
          ts: (j['ts'] as num?)?.toDouble() ?? 0.0,
        );
      case 'alert':
        return WsAlert(
          alertId: (j['alert_id'] as num).toInt(),
          sessionId: j['session_id'] as String,
          kind: AlertKind.fromWire(j['kind'] as String),
          ts: (j['ts'] as num?)?.toDouble() ?? 0.0,
        );
      case 'session_new':
        return WsSessionNew(
          session: Session.fromJson(j['session'] as Map<String, dynamic>),
        );
      case 'session_end':
        return WsSessionEnd(sessionId: j['session_id'] as String);
      case 'compact_boundary':
        return WsCompactBoundary(sessionId: j['session_id'] as String);
      case 'resync':
        return const WsResync();
      case 'ping':
        return const WsPing();
      default:
        return null;
    }
  }
}

class WsSnapshot extends WsMessage {
  final List<Session> sessions;
  final List<Alert> unackAlerts;
  final int highWaterId;
  const WsSnapshot({
    required this.sessions,
    required this.unackAlerts,
    required this.highWaterId,
  });
}

class WsEvent extends WsMessage {
  final String sessionId;
  final Event event;
  const WsEvent({required this.sessionId, required this.event});
}

class WsState extends WsMessage {
  final String sessionId;
  final SessionState state;
  final double since;
  const WsState({required this.sessionId, required this.state, required this.since});
}

class WsPrompt extends WsMessage {
  final String sessionId;
  final String prompt;
  final double ts;
  const WsPrompt({required this.sessionId, required this.prompt, required this.ts});
}

class WsAlert extends WsMessage {
  final int alertId;
  final String sessionId;
  final AlertKind kind;
  final double ts;
  const WsAlert({
    required this.alertId,
    required this.sessionId,
    required this.kind,
    required this.ts,
  });
}

class WsSessionNew extends WsMessage {
  final Session session;
  const WsSessionNew({required this.session});
}

class WsSessionEnd extends WsMessage {
  final String sessionId;
  const WsSessionEnd({required this.sessionId});
}

/// Broadcast when `/compact` has written a new `compact_boundary` record to
/// the transcript. The frontend flushes its ring buffer + headline for this
/// session and refetches from the backend.
class WsCompactBoundary extends WsMessage {
  final String sessionId;
  const WsCompactBoundary({required this.sessionId});
}

class WsResync extends WsMessage {
  const WsResync();
}

class WsPing extends WsMessage {
  const WsPing();
}
