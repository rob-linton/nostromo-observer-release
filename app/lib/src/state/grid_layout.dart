import 'dart:async';
import 'dart:convert';

import 'package:flutter/foundation.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';
import 'package:shared_preferences/shared_preferences.dart';

import '../data/models/session.dart';
import 'hidden_sessions.dart';
import 'providers.dart';

@immutable
class GridLayout {
  final int rows;
  final int cols;
  final Map<String, int> placements;

  const GridLayout({
    required this.rows,
    required this.cols,
    required this.placements,
  });

  int get cellCount => rows * cols;

  GridLayout copyWith({
    int? rows,
    int? cols,
    Map<String, int>? placements,
  }) =>
      GridLayout(
        rows: rows ?? this.rows,
        cols: cols ?? this.cols,
        placements: placements ?? this.placements,
      );

  Map<String, dynamic> toJson() => {
        'rows': rows,
        'cols': cols,
        'placements': placements,
      };

  factory GridLayout.fromJson(Map<String, dynamic> j) {
    final rows = (j['rows'] as num?)?.toInt() ?? 2;
    final cols = (j['cols'] as num?)?.toInt() ?? 2;
    final raw = (j['placements'] as Map?)?.cast<String, dynamic>() ?? const {};
    final placements = <String, int>{
      for (final e in raw.entries)
        if (e.value is num) e.key: (e.value as num).toInt()
    };
    return GridLayout(rows: rows, cols: cols, placements: placements);
  }

  static const GridLayout defaultLayout =
      GridLayout(rows: 2, cols: 2, placements: {});
}

class GridLayoutNotifier extends StateNotifier<GridLayout> {
  static const _prefsKey = 'grid_layout_v1';
  static const _seenKey = 'grid_layout_seen_cwds_v1';

  final Set<String> _seenCwds = <String>{};

  GridLayoutNotifier() : super(GridLayout.defaultLayout) {
    _load();
  }

  Future<void> _load() async {
    try {
      final prefs = await SharedPreferences.getInstance();
      final raw = prefs.getString(_prefsKey);
      if (raw != null && raw.isNotEmpty) {
        final map = jsonDecode(raw) as Map<String, dynamic>;
        state = GridLayout.fromJson(map);
      }
      final seenRaw = prefs.getString(_seenKey);
      if (seenRaw != null && seenRaw.isNotEmpty) {
        final list = (jsonDecode(seenRaw) as List).cast<String>();
        _seenCwds.addAll(list);
      }
      _seenCwds.addAll(state.placements.keys);
    } catch (e) {
      debugPrint('grid_layout load failed: $e');
    }
  }

  Future<void> _save(GridLayout layout) async {
    try {
      final prefs = await SharedPreferences.getInstance();
      await prefs.setString(_prefsKey, jsonEncode(layout.toJson()));
    } catch (e) {
      debugPrint('grid_layout save failed: $e');
    }
  }

  Future<void> _saveSeen() async {
    try {
      final prefs = await SharedPreferences.getInstance();
      await prefs.setString(_seenKey, jsonEncode(_seenCwds.toList()));
    } catch (e) {
      debugPrint('grid_layout seen save failed: $e');
    }
  }

  void autoPlaceIfNew(Iterable<String> cwds) {
    final occupied = state.placements.values.toSet();
    final next = Map<String, int>.from(state.placements);
    var changed = false;
    var seenChanged = false;
    for (final cwd in cwds) {
      if (_seenCwds.contains(cwd)) continue;
      _seenCwds.add(cwd);
      seenChanged = true;
      if (next.containsKey(cwd)) continue;
      int? target;
      for (var i = 0; i < state.cellCount; i++) {
        if (!occupied.contains(i)) {
          target = i;
          break;
        }
      }
      if (target == null) continue; // grid full → session stays in tray
      next[cwd] = target;
      occupied.add(target);
      changed = true;
    }
    if (changed) {
      final updated = state.copyWith(placements: next);
      state = updated;
      _save(updated);
    }
    if (seenChanged) {
      _saveSeen();
    }
  }

  void place(String cwd, int cellIndex) {
    if (cellIndex < 0 || cellIndex >= state.cellCount) return;
    if (_seenCwds.add(cwd)) _saveSeen();
    final next = Map<String, int>.from(state.placements);
    final previousOfIncoming = next.remove(cwd);
    String? displaced;
    for (final e in next.entries) {
      if (e.value == cellIndex) {
        displaced = e.key;
        break;
      }
    }
    if (displaced != null) {
      next.remove(displaced);
    }
    next[cwd] = cellIndex;
    if (displaced != null && previousOfIncoming != null) {
      next[displaced] = previousOfIncoming;
    }
    final updated = state.copyWith(placements: next);
    state = updated;
    _save(updated);
  }

  void unplace(String cwd) {
    if (_seenCwds.add(cwd)) _saveSeen();
    if (!state.placements.containsKey(cwd)) return;
    final next = Map<String, int>.from(state.placements)..remove(cwd);
    final updated = state.copyWith(placements: next);
    state = updated;
    _save(updated);
  }

  void resize(int rows, int cols) {
    if (rows < 1 || cols < 1) return;
    if (rows == state.rows && cols == state.cols) return;
    final newCount = rows * cols;
    final next = <String, int>{
      for (final e in state.placements.entries)
        if (e.value < newCount) e.key: e.value
    };
    final updated = GridLayout(rows: rows, cols: cols, placements: next);
    state = updated;
    _save(updated);
  }

  void forget(String cwd) => unplace(cwd);
}

final gridLayoutProvider =
    StateNotifierProvider<GridLayoutNotifier, GridLayout>(
  (ref) => GridLayoutNotifier(),
);

final gridAutoPlaceObserverProvider = Provider<void>((ref) {
  final byCwd = ref.watch(visibleSessionsByCwdProvider);
  Future<void>.microtask(() {
    ref.read(gridLayoutProvider.notifier).autoPlaceIfNew(byCwd.keys);
  });
  return;
});

final visibleSessionsByCwdProvider = Provider<Map<String, Session>>((ref) {
  final map = ref.watch(sessionsProvider);
  final hidden = ref.watch(hiddenSessionsProvider);
  final newestByCwd = <String, Session>{};
  for (final s in map.values) {
    if (hidden.contains(s.sessionId)) continue;
    final cur = newestByCwd[s.cwd];
    if (cur == null || s.lastEventAt > cur.lastEventAt) {
      newestByCwd[s.cwd] = s;
    }
  }
  return newestByCwd;
});

final trayedSessionsProvider = Provider<List<Session>>((ref) {
  final byCwd = ref.watch(visibleSessionsByCwdProvider);
  final layout = ref.watch(gridLayoutProvider);
  final placed = layout.placements.keys.toSet();
  final list = byCwd.entries
      .where((e) => !placed.contains(e.key))
      .map((e) => e.value)
      .toList();
  list.sort((a, b) => b.lastEventAt.compareTo(a.lastEventAt));
  return list;
});

final placedSessionsProvider = Provider<Map<int, Session>>((ref) {
  final byCwd = ref.watch(visibleSessionsByCwdProvider);
  final layout = ref.watch(gridLayoutProvider);
  final out = <int, Session>{};
  for (final entry in layout.placements.entries) {
    final s = byCwd[entry.key];
    if (s == null) continue;
    if (entry.value >= layout.cellCount) continue;
    out[entry.value] = s;
  }
  return out;
});
