import 'dart:async';
import 'dart:convert';

import 'package:flutter/foundation.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';
import 'package:shared_preferences/shared_preferences.dart';

import '../data/models/session.dart';
import '../data/models/session_state.dart';
import 'hidden_sessions.dart';
import 'providers.dart';

/// Persisted per-user ordering of session cards.
///
/// * Appends a session id the very first time we see it (arrival order).
/// * Otherwise never changes order — state transitions and events never
///   re-sort. The user's drag is the ONLY thing that reorders.
/// * Stored in `shared_preferences` under [_prefsKey] as a JSON string array.
class SessionOrderNotifier extends StateNotifier<List<String>> {
  static const _prefsKey = 'session_order_v1';

  final Ref ref;
  ProviderSubscription<Map<String, Session>>? _sub;

  SessionOrderNotifier(this.ref) : super(const []) {
    // Load persisted order, THEN subscribe to the session map so we append
    // arrivals in order.
    _load().whenComplete(_subscribeToSessions);
  }

  void _subscribeToSessions() {
    // Seed against any sessions already present at subscribe time.
    _maybeAppend(ref.read(sessionsProvider).keys);
    _sub = ref.listen<Map<String, Session>>(sessionsProvider, (prev, next) {
      _maybeAppend(next.keys);
    });
  }

  @override
  void dispose() {
    _sub?.close();
    super.dispose();
  }

  Future<void> _load() async {
    try {
      final prefs = await SharedPreferences.getInstance();
      final raw = prefs.getString(_prefsKey);
      if (raw == null || raw.isEmpty) return;
      final list = (jsonDecode(raw) as List).cast<String>();
      state = list;
    } catch (e) {
      debugPrint('session_order load failed: $e');
    }
  }

  Future<void> _save(List<String> order) async {
    try {
      final prefs = await SharedPreferences.getInstance();
      await prefs.setString(_prefsKey, jsonEncode(order));
    } catch (e) {
      debugPrint('session_order save failed: $e');
    }
  }

  /// Append any session ids from [incoming] that we haven't seen before. New
  /// arrivals go to the END of the list (user can move them).
  void _maybeAppend(Iterable<String> incoming) {
    final known = state.toSet();
    final additions = incoming.where((id) => !known.contains(id)).toList();
    if (additions.isEmpty) return;
    final next = [...state, ...additions];
    state = next;
    _save(next);
  }

  /// User dragged a card. [currentRendered] is the id list as actually drawn
  /// (so we can cope with any transient ids not yet in `state`).
  void reorder(List<String> currentRendered, int oldIndex, int newIndex) {
    // ReorderableListView convention: dragging down bumps newIndex past self.
    if (newIndex > oldIndex) newIndex -= 1;
    final list = List<String>.from(currentRendered);
    if (oldIndex < 0 || oldIndex >= list.length) return;
    final id = list.removeAt(oldIndex);
    final insertAt = newIndex.clamp(0, list.length);
    list.insert(insertAt, id);
    state = list;
    _save(list);
  }

  /// Drop ids that no longer correspond to a session (e.g. a session ended
  /// and the backend pruned it). Keeps the persisted list from growing
  /// unbounded; does not disturb order of remaining entries.
  void prune(Set<String> existingIds) {
    if (state.isEmpty) return;
    final kept = state.where(existingIds.contains).toList();
    if (kept.length != state.length) {
      state = kept;
      _save(kept);
    }
  }
}

final sessionOrderProvider =
    StateNotifierProvider<SessionOrderNotifier, List<String>>(
  (ref) => SessionOrderNotifier(ref),
);

/// Sessions rendered in user-chosen order. Zero automatic re-sorting on
/// state / event / alert changes.
///
/// If a session happens to be missing from the order list (extremely narrow
/// race between first WS event and the order notifier's subscription firing),
/// it's appended to the end as a fallback.
/// "Stale" = unlikely to be the session the user currently cares about.
/// Sessions in `starting` / `abandoned` / `ended` are only shown when they
/// are the ONLY session for their cwd. If an active session exists in the
/// same cwd, the stale ones are hidden automatically.
bool _isStale(SessionState s) =>
    s == SessionState.starting ||
    s == SessionState.abandoned ||
    s == SessionState.ended;

final orderedSessionsProvider = Provider<List<Session>>((ref) {
  final map = ref.watch(sessionsProvider);
  final order = ref.watch(sessionOrderProvider);
  final hidden = ref.watch(hiddenSessionsProvider);
  if (map.isEmpty) return const [];

  // Deduplicate: for each cwd group that has at least one non-stale session,
  // drop the stale ones. This kills the "14-minute `starting` ghost" that
  // shows up next to a live session for the same project.
  final hasLiveInCwd = <String, bool>{};
  for (final s in map.values) {
    if (!_isStale(s.state)) {
      hasLiveInCwd[s.cwd] = true;
    }
  }
  bool shouldDrop(Session s) =>
      _isStale(s.state) && (hasLiveInCwd[s.cwd] ?? false);

  final result = <Session>[];
  final seen = <String>{};

  for (final id in order) {
    if (hidden.contains(id)) continue;
    final s = map[id];
    if (s == null) continue;
    if (shouldDrop(s)) continue;
    result.add(s);
    seen.add(id);
  }
  for (final entry in map.entries) {
    if (seen.contains(entry.key)) continue;
    if (hidden.contains(entry.key)) continue;
    if (shouldDrop(entry.value)) continue;
    result.add(entry.value);
  }
  return result;
});
