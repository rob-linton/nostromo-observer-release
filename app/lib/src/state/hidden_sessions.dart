import 'dart:async';
import 'dart:convert';

import 'package:flutter/foundation.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';
import 'package:shared_preferences/shared_preferences.dart';

import '../data/models/session_state.dart';
import '../data/models/ws_message.dart';
import 'providers.dart';

class HiddenSessionsNotifier extends StateNotifier<Set<String>> {
  static const _prefsKey = 'hidden_sessions_v1';

  final Ref ref;
  StreamSubscription<WsMessage>? _wsSub;

  HiddenSessionsNotifier(this.ref) : super(const {}) {
    _load();
    _subscribeToWs();
  }

  @override
  void dispose() {
    _wsSub?.cancel();
    super.dispose();
  }

  Future<void> _load() async {
    try {
      final prefs = await SharedPreferences.getInstance();
      final raw = prefs.getString(_prefsKey);
      if (raw == null || raw.isEmpty) return;
      state = (jsonDecode(raw) as List).cast<String>().toSet();
    } catch (e) {
      debugPrint('hidden_sessions load failed: $e');
    }
  }

  Future<void> _save(Set<String> next) async {
    try {
      final prefs = await SharedPreferences.getInstance();
      await prefs.setString(_prefsKey, jsonEncode(next.toList()));
    } catch (e) {
      debugPrint('hidden_sessions save failed: $e');
    }
  }

  void _subscribeToWs() {
    _wsSub = ref.read(wsClientProvider).stream.listen(_onMsg);
  }

  void _onMsg(WsMessage m) {
    switch (m) {
      case WsState s:
        if (_isActive(s.state)) _autoUnhide(s.sessionId);
      case WsAlert a:
        _autoUnhide(a.sessionId);
      default:
        break;
    }
  }

  bool _isActive(SessionState s) => switch (s) {
        SessionState.busyTool ||
        SessionState.busyThinking ||
        SessionState.waitingInput ||
        SessionState.error =>
          true,
        _ => false,
      };

  void _autoUnhide(String sessionId) {
    if (!state.contains(sessionId)) return;
    final next = Set<String>.from(state)..remove(sessionId);
    state = next;
    _save(next);
  }

  void hide(String sessionId) {
    if (state.contains(sessionId)) return;
    final next = Set<String>.from(state)..add(sessionId);
    state = next;
    _save(next);
  }

  void unhide(String sessionId) {
    if (!state.contains(sessionId)) return;
    final next = Set<String>.from(state)..remove(sessionId);
    state = next;
    _save(next);
  }

  void clear() {
    if (state.isEmpty) return;
    state = const {};
    _save(const {});
  }

  bool isHidden(String sessionId) => state.contains(sessionId);
}

final hiddenSessionsProvider =
    StateNotifierProvider<HiddenSessionsNotifier, Set<String>>(
  (ref) => HiddenSessionsNotifier(ref),
);
