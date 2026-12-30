import 'package:flutter_test/flutter_test.dart';
import 'package:term/src/cost_levers.dart';
import 'package:term/src/env.dart';

void main() {
  group('resolveCompactWindow', () {
    test('unset or empty → the 500K default', () {
      expect(resolveCompactWindow({}), kDefaultCompactWindow);
      expect(resolveCompactWindow({'OBSERVER_TERM_COMPACT_WINDOW': ' '}), 500000);
    });
    test('off / 0 / default → Claude Code default (null)', () {
      for (final v in ['off', 'OFF', '0', 'default']) {
        expect(resolveCompactWindow({'OBSERVER_TERM_COMPACT_WINDOW': v}), isNull);
      }
    });
    test('a number in range is used; out of range or junk → default', () {
      expect(resolveCompactWindow({'OBSERVER_TERM_COMPACT_WINDOW': '200000'}), 200000);
      expect(resolveCompactWindow({'OBSERVER_TERM_COMPACT_WINDOW': '50000'}), 500000);
      expect(resolveCompactWindow({'OBSERVER_TERM_COMPACT_WINDOW': '2000000'}), 500000);
      expect(resolveCompactWindow({'OBSERVER_TERM_COMPACT_WINDOW': '3OOk'}), 500000);
    });
  });

  group('compaction env', () {
    test('a pane receives the default compact window', () {
      final env = buildEnvAllowlist(paneId: 'p', env: const {});
      expect(env['CLAUDE_CODE_AUTO_COMPACT_WINDOW'], '500000');
    });
    test('an explicit CLAUDE_CODE_AUTO_COMPACT_WINDOW in the term env wins', () {
      final env = buildEnvAllowlist(
          paneId: 'p', env: const {'CLAUDE_CODE_AUTO_COMPACT_WINDOW': '700000'});
      expect(env['CLAUDE_CODE_AUTO_COMPACT_WINDOW'], '700000');
    });
    test('off leaves it unset', () {
      final env = buildEnvAllowlist(
          paneId: 'p', env: const {'OBSERVER_TERM_COMPACT_WINDOW': 'off'});
      expect(env.containsKey('CLAUDE_CODE_AUTO_COMPACT_WINDOW'), isFalse);
    });
  });
}
