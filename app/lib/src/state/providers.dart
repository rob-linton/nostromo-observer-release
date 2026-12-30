import 'dart:async';

import 'package:flutter_riverpod/flutter_riverpod.dart';

import '../data/api_client.dart';
import '../data/models/alert.dart';
import '../data/models/session.dart';
import '../data/models/session_state.dart';
import '../data/models/ws_message.dart';
import '../data/ws_client.dart';


const _kMaxPrompts = 50;

final apiClientProvider = Provider<ApiClient>((ref) => ApiClient());

final wsClientProvider = Provider<WsClient>((ref) {
  final client = WsClient(api: ref.watch(apiClientProvider));
  ref.onDispose(client.dispose);
  return client;
});

final connectionStatusProvider = StreamProvider<WsConnectionStatus>((ref) {
  return ref.watch(wsClientProvider).status;
});


class SessionsNotifier extends StateNotifier<Map<String, Session>> {
  final Ref ref;
  StreamSubscription? _sub;
  Timer? _promptPoll;
  final Set<String> _promptFetchInFlight = {};

  SessionsNotifier(this.ref) : super(const {}) {
    _sub = ref.read(wsClientProvider).stream.listen(_onMsg);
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

  Future<void> _refreshPrompts(String sessionId) async {
    if (_promptFetchInFlight.contains(sessionId)) return;
    _promptFetchInFlight.add(sessionId);
    try {
      final api = ref.read(apiClientProvider);
      final resp = await api.getPrompts(sessionId, limit: _kMaxPrompts);
      final existing = state[sessionId];
      if (existing == null) return;
      final sameLen = existing.lastPrompts.length == resp.prompts.length;
      final sameTexts = sameLen &&
          List.generate(resp.prompts.length, (i) => i).every(
            (i) => existing.lastPrompts[i].prompt == resp.prompts[i].prompt,
          );
      final sameHeadline = existing.headline == resp.headline;
      if (sameTexts && sameHeadline) return;
      state = {
        ...state,
        sessionId: existing.copyWith(
          lastPrompts: resp.prompts,
          headline: resp.headline,
          resetHeadline: resp.headline == null,
        ),
      };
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
        while (updated.length > _kMaxPrompts) {
          updated.removeLast();
        }
        final nextHeadline = s.headline ?? p.prompt;
        state = {
          ...state,
          p.sessionId: s.copyWith(
            lastPrompts: updated,
            headline: nextHeadline,
          ),
        };
      case WsCompactBoundary cb:
        final s = state[cb.sessionId];
        if (s == null) return;
        state = {
          ...state,
          cb.sessionId: s.copyWith(
            lastPrompts: const [],
            resetHeadline: true,
          ),
        };
        unawaited(_refreshPrompts(cb.sessionId));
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
  final Map<String, Timer> _expiryTimers = {};

  static const Duration pulseDuration = Duration(seconds: 5);

  AlertingNotifier(this.ref) : super(AlertingState.empty);

  void replaceAll(Set<String> ids, List<Alert> alerts) {
    final api = ref.read(apiClientProvider);
    for (final a in alerts) {
      unawaited(api.ackAlert(a.id).catchError((_) => false));
    }
    state = AlertingState.empty;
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
    _scheduleExpiry(a.sessionId);
  }

  void _scheduleExpiry(String sessionId) {
    _expiryTimers.remove(sessionId)?.cancel();
    _expiryTimers[sessionId] = Timer(pulseDuration, () {
      _expiryTimers.remove(sessionId);
      _expire(sessionId);
    });
  }

  void _expire(String sessionId) {
    final pending = state.alertsFor(sessionId);
    if (pending.isEmpty) return;
    state = state.removeSession(sessionId);
    final api = ref.read(apiClientProvider);
    for (final a in pending) {
      unawaited(api.ackAlert(a.id).catchError((_) => false));
    }
  }

  @override
  void dispose() {
    for (final t in _expiryTimers.values) {
      t.cancel();
    }
    _expiryTimers.clear();
    super.dispose();
  }
}

final alertingSessionsProvider =
    StateNotifierProvider<AlertingNotifier, AlertingState>(
  (ref) => AlertingNotifier(ref),
);

final cardAlertingProvider = Provider.family<bool, String>((ref, cwd) {
  final alerts = ref.watch(alertingSessionsProvider);
  if (alerts.sessionIds.isEmpty) return false;
  final sessions = ref.watch(sessionsProvider);
  for (final sid in alerts.sessionIds) {
    final s = sessions[sid];
    if (s != null && s.cwd == cwd) return true;
  }
  return false;
});


class StickyAlertNotifier extends StateNotifier<Set<String>> {
  final Ref ref;
  StreamSubscription? _sub;

  StickyAlertNotifier(this.ref) : super(const {}) {
    _sub = ref.read(wsClientProvider).stream.listen((m) {
      if (m is WsAlert) _onAlert(m);
    });
  }

  void _onAlert(WsAlert a) {
    final cwd = ref.read(sessionsProvider)[a.sessionId]?.cwd;
    if (cwd == null || state.contains(cwd)) return;
    state = {...state, cwd};
  }

  void clearAll() {
    if (state.isEmpty) return;
    state = const {};
  }

  @override
  void dispose() {
    _sub?.cancel();
    super.dispose();
  }
}

final stickyAlertCwdsProvider =
    StateNotifierProvider<StickyAlertNotifier, Set<String>>(
  (ref) => StickyAlertNotifier(ref),
);
