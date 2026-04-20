import 'package:flutter_test/flutter_test.dart';
import 'package:session_observer/src/state/grid_layout.dart';
import 'package:shared_preferences/shared_preferences.dart';

void main() {
  setUp(() {
    // Every test starts with a fresh, empty prefs store so persistence
    // assertions aren't polluted by prior tests.
    SharedPreferences.setMockInitialValues({});
  });

  test('defaults to 2x2 with no placements', () {
    final n = GridLayoutNotifier();
    expect(n.state.rows, 2);
    expect(n.state.cols, 2);
    expect(n.state.placements, isEmpty);
    expect(n.state.cellCount, 4);
  });

  test('place assigns a cwd to a cell', () {
    final n = GridLayoutNotifier();
    n.place('/proj/a', 0);
    expect(n.state.placements['/proj/a'], 0);
  });

  test('place on an occupied cell swaps occupants when both had placements',
      () {
    final n = GridLayoutNotifier();
    n.place('/proj/a', 0);
    n.place('/proj/b', 1);
    // Drop /proj/a onto cell 1 — /proj/b should swap into cell 0.
    n.place('/proj/a', 1);
    expect(n.state.placements['/proj/a'], 1);
    expect(n.state.placements['/proj/b'], 0);
  });

  test('place from tray onto occupied cell evicts the occupant', () {
    final n = GridLayoutNotifier();
    n.place('/proj/a', 0);
    // /proj/b has no prior placement — place onto cell 0.
    n.place('/proj/b', 0);
    expect(n.state.placements['/proj/b'], 0);
    // /proj/a had no origin cell to swap into; it goes back to the tray.
    expect(n.state.placements.containsKey('/proj/a'), isFalse);
  });

  test('unplace removes a placement without touching others', () {
    final n = GridLayoutNotifier();
    n.place('/proj/a', 0);
    n.place('/proj/b', 1);
    n.unplace('/proj/a');
    expect(n.state.placements.containsKey('/proj/a'), isFalse);
    expect(n.state.placements['/proj/b'], 1);
  });

  test('resize keeps placements that fit the new grid', () {
    final n = GridLayoutNotifier();
    n.resize(3, 3);
    n.place('/a', 0);
    n.place('/b', 4);
    n.place('/c', 8);
    // Shrink to 2x2 (4 cells, indices 0..3). /b and /c no longer fit.
    n.resize(2, 2);
    expect(n.state.rows, 2);
    expect(n.state.cols, 2);
    expect(n.state.placements['/a'], 0);
    expect(n.state.placements.containsKey('/b'), isFalse);
    expect(n.state.placements.containsKey('/c'), isFalse);
  });

  test('rejects out-of-bounds placement', () {
    final n = GridLayoutNotifier();
    n.place('/a', 10);
    expect(n.state.placements, isEmpty);
    n.place('/a', -1);
    expect(n.state.placements, isEmpty);
  });

  test('forget is equivalent to unplace', () {
    final n = GridLayoutNotifier();
    n.place('/a', 0);
    n.forget('/a');
    expect(n.state.placements, isEmpty);
  });

  test('placements round-trip through SharedPreferences', () async {
    final n1 = GridLayoutNotifier();
    n1.resize(3, 2);
    n1.place('/proj/x', 2);
    n1.place('/proj/y', 5);
    // Give the async _save a moment to flush.
    await Future<void>.delayed(const Duration(milliseconds: 10));

    final n2 = GridLayoutNotifier();
    await Future<void>.delayed(const Duration(milliseconds: 10));
    expect(n2.state.rows, 3);
    expect(n2.state.cols, 2);
    expect(n2.state.placements['/proj/x'], 2);
    expect(n2.state.placements['/proj/y'], 5);
  });

  test('GridLayout.fromJson tolerates missing fields', () {
    final l = GridLayout.fromJson(const <String, dynamic>{});
    expect(l.rows, 2);
    expect(l.cols, 2);
    expect(l.placements, isEmpty);
  });

  test('autoPlaceIfNew fills empty cells in order for never-seen cwds',
      () async {
    final n = GridLayoutNotifier();
    // Give _load a moment to flush.
    await Future<void>.delayed(const Duration(milliseconds: 10));
    n.autoPlaceIfNew(['/a', '/b', '/c']);
    // 2x2 grid → all three fit.
    expect(n.state.placements['/a'], 0);
    expect(n.state.placements['/b'], 1);
    expect(n.state.placements['/c'], 2);
  });

  test('autoPlaceIfNew does nothing for cwds already placed', () async {
    final n = GridLayoutNotifier();
    await Future<void>.delayed(const Duration(milliseconds: 10));
    n.place('/a', 3);
    n.autoPlaceIfNew(['/a']);
    expect(n.state.placements['/a'], 3);
  });

  test('autoPlaceIfNew does not re-place a cwd the user unplaced', () async {
    final n = GridLayoutNotifier();
    await Future<void>.delayed(const Duration(milliseconds: 10));
    n.autoPlaceIfNew(['/a']);
    expect(n.state.placements['/a'], 0);
    n.unplace('/a');
    // Now the session re-appears (events keep firing): auto-place must
    // NOT reinstate it, because the user explicitly dragged it away.
    n.autoPlaceIfNew(['/a']);
    expect(n.state.placements.containsKey('/a'), isFalse);
  });

  test('autoPlaceIfNew overflows to tray when grid is full', () async {
    final n = GridLayoutNotifier();
    await Future<void>.delayed(const Duration(milliseconds: 10));
    // Default grid is 2x2 → 4 cells.
    n.autoPlaceIfNew(['/a', '/b', '/c', '/d']);
    n.autoPlaceIfNew(['/e']);
    expect(n.state.placements.containsKey('/e'), isFalse);
  });
}
