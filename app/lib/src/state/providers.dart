import 'dart:async';

import 'package:flutter_riverpod/flutter_riverpod.dart';

import '../data/api_client.dart';
import '../data/models/alert.dart';
import '../data/models/session.dart';
import '../data/models/session_state.dart';
import '../data/models/ws_message.dart';
import '../data/ws_client.dart';

// ---------- singletons ----------

final apiClientProvider = Provider<ApiClient>((ref) => ApiClient());

final wsClientProvider = Provider<WsClient>((ref) {
  final client = WsClient(api: ref.watch(apiClientProvider));
  ref.onDispose(client.dispose);
  return client;
});

final connectionStatusProvider = StreamProvider<WsConnectionStatus>((ref) {
  return ref.watch(wsClientProvider).status;
});

// ---------- sessions map ----------

/// Map keyed by session_id. Bootstraps from the first `WsSnapshot`, then
/// applies incremental WS messages. Single source of truth for session-card UI.
class SessionsNotifier extends StateNotifier<Map<String, Session>> {
  final Ref ref;
  StreamSubscription? _sub;
  Timer? _promptPoll;
  // Coalesce per-session prompt refetches — at most one in flight at a time.
  final Set<String> _promptFetchInFlight = {};

  SessionsNotifier(this.ref) : super(const {}) {
    _sub = ref.read(wsClientProvider).stream.listen(_onMsg);
    // Poll active sessions for prompt-freshness every 5 s. VS Code sessions
    // don't fire UserPromptSubmit hooks reliably, so we can't depend on an
    // event-driven refresh.
    _promptPoll = Timer.periodic(const Duration(seconds: 5), (_) {
      for (final entry in state.entries) {
        if (_isActive(entry.value.state)) {
          unawaited(_refreshPrompts(entry.key));
        }
      }
    });
  }

  static bool _isActive(SessionState s) =>
      s == SessionState.busyTool ||
      s == SessionState.busyThinking ||
      s == SessionState.waitingInput;

  @override
  void dispose() {
    _promptPoll?.cancel();
    _sub?.cancel();
    super.dispose();
  }

  /// Async refetch of the last-5 prompts for a session. Used after any event
  /// for that session arrives — the VS Code extension doesn't fire a
  /// `UserPromptSubmit` hook, so the only reliable way to keep prompts fresh
  /// is to re-read the session's transcript (which the backend does on
  /// every `/sessions/:id/prompts` call).
  Future<void> _refreshPrompts(String sessionId) async {
    if (_promptFetchInFlight.contains(sessionId)) return;
    _promptFetchInFlight.add(sessionId);
    try {
      final api = ref.read(apiClientProvider);
      final fresh = await api.getPrompts(sessionId, limit: 5);
      final existing = state[sessionId];
      if (existing == null) return;
      // Only update if something actually changed to avoid a rebuild storm.
      final sameLen = existing.lastPrompts.length == fresh.length;
      final sameTexts = sameLen &&
          List.generate(fresh.length, (i) => i).every(
            (i) => existing.lastPrompts[i].prompt == fresh[i].prompt,
          );
      if (sameTexts) return;
      state = {...state, sessionId: existing.copyWith(lastPrompts: fresh)};
    } catch (_) {
      /* best-effort */
    } finally {
      _promptFetchInFlight.remove(sessionId);
    }
  }

  void _onMsg(WsMessage m) {
    switch (m) {
      case WsSnapshot s:
        final map = <String, Session>{};
        for (final ses in s.sessions) {
          map[ses.sessionId] = ses;
        }
        state = map;
        // Also seed the alert set.
        ref.read(alertingSessionsProvider.notifier)
            .replaceAll(s.unackAlerts.map((a) => a.sessionId).toSet(), s.unackAlerts);
      case WsEvent e:
        final s = state[e.sessionId];
        if (s == null) return;
        String? newTool = s.currentTool;
        bool reset = false;
        if (e.event.hookEvent == 'PreToolUse') {
          newTool = e.event.toolName;
        } else if (e.event.hookEvent == 'PostToolUse' || e.event.hookEvent == 'Stop') {
          reset = true;
        }
        state = {
          ...state,
          e.sessionId: s.copyWith(
            lastEventAt: e.event.ts,
            lastEventId: e.event.id,
            currentTool: reset ? null : newTool,
            resetCurrentTool: reset,
          ),
        };
        // Prompt freshness is driven by the 5 s poll above, not by per-event
        // refetch — the VS Code extension doesn't fire UserPromptSubmit
        // reliably, so individual events here wouldn't catch new prompts anyway.
      case WsState st:
        final s = state[st.sessionId];
        if (s == null) return;
        state = {...state, st.sessionId: s.copyWith(state: st.state)};
      case WsPrompt p:
        final s = state[p.sessionId];
        if (s == null) return;
        final updated = <SessionPrompt>[
          SessionPrompt(ts: p.ts, prompt: p.prompt),
          ...s.lastPrompts,
        ];
        while (updated.length > 5) {
          updated.removeLast();
        }
        state = {...state, p.sessionId: s.copyWith(lastPrompts: updated)};
      case WsSessionNew n:
        state = {...state, n.session.sessionId: n.session};
      case WsSessionEnd e:
        final s = state[e.sessionId];
        if (s == null) return;
        state = {...state, e.sessionId: s.copyWith(state: SessionState.ended)};
      case WsAlert a:
        ref.read(alertingSessionsProvider.notifier).add(a);
      case WsResync _:
      case WsPing _:
        break;
    }
  }
}

final sessionsProvider =
    StateNotifierProvider<SessionsNotifier, Map<String, Session>>(
  (ref) => SessionsNotifier(ref),
);

/// Sorted list view for the UI — alerting first, then waiting_input, then
/// busy by recency, then idle/ended.
final sortedSessionsProvider = Provider<List<Session>>((ref) {
  final map = ref.watch(sessionsProvider);
  final alerting = ref.watch(alertingSessionsProvider);
  final list = map.values.toList();
  list.sort((a, b) {
    final aAlert = alerting.isAlerting(a.sessionId) ? 0 : 1;
    final bAlert = alerting.isAlerting(b.sessionId) ? 0 : 1;
    if (aAlert != bAlert) return aAlert - bAlert;
    final aWait = a.state == SessionState.waitingInput ? 0 : 1;
    final bWait = b.state == SessionState.waitingInput ? 0 : 1;
    if (aWait != bWait) return aWait - bWait;
    final aBusy = (a.state == SessionState.busyTool ||
            a.state == SessionState.busyThinking)
        ? 0
        : 1;
    final bBusy = (b.state == SessionState.busyTool ||
            b.state == SessionState.busyThinking)
        ? 0
        : 1;
    if (aBusy != bBusy) return aBusy - bBusy;
    return b.lastEventAt.compareTo(a.lastEventAt);
  });
  return list;
});

// ---------- alerting sessions ----------

/// Tracks which sessions currently have unacknowledged alerts AND the most
/// recent alert id for each so the UI can fire audio / animate / call the ack
/// endpoint on tap.
class AlertingState {
  final Map<String, List<Alert>> _alertsBySession;
  const AlertingState(this._alertsBySession);

  static const AlertingState empty = AlertingState({});

  Set<String> get sessionIds => _alertsBySession.keys.toSet();
  bool isAlerting(String sessionId) => _alertsBySession.containsKey(sessionId);
  List<Alert> alertsFor(String sessionId) => _alertsBySession[sessionId] ?? const [];

  AlertingState add(Alert a) {
    final next = Map<String, List<Alert>>.from(_alertsBySession);
    final existing = List<Alert>.from(next[a.sessionId] ?? const []);
    existing.add(a);
    next[a.sessionId] = existing;
    return AlertingState(next);
  }

  AlertingState removeSession(String sessionId) {
    final next = Map<String, List<Alert>>.from(_alertsBySession);
    next.remove(sessionId);
    return AlertingState(next);
  }
}

class AlertingNotifier extends StateNotifier<AlertingState> {
  final Ref ref;
  AlertingNotifier(this.ref) : super(AlertingState.empty);

  void replaceAll(Set<String> ids, List<Alert> alerts) {
    final grouped = <String, List<Alert>>{};
    for (final a in alerts) {
      grouped.putIfAbsent(a.sessionId, () => []).add(a);
    }
    state = AlertingState(grouped);
  }

  void add(WsAlert wa) {
    final a = Alert(
      id: wa.alertId,
      ts: wa.ts,
      sessionId: wa.sessionId,
      kind: wa.kind,
      triggerEventId: 0,
    );
    state = state.add(a);
  }

  /// User tapped the card — clear alerts for that session and fire REST acks.
  Future<void> acknowledgeSession(String sessionId) async {
    final pending = state.alertsFor(sessionId);
    state = state.removeSession(sessionId);
    final api = ref.read(apiClientProvider);
    for (final a in pending) {
      try {
        await api.ackAlert(a.id);
      } catch (_) {
        /* best-effort */
      }
    }
  }
}

final alertingSessionsProvider =
    StateNotifierProvider<AlertingNotifier, AlertingState>(
  (ref) => AlertingNotifier(ref),
);

/// Which session (if any) the user has clicked to expand into fullscreen.
/// `null` = render the stack of collapsed cards.
final expandedSessionIdProvider = StateProvider<String?>((_) => null);
