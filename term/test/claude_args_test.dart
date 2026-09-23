import 'package:flutter_test/flutter_test.dart';
import 'package:term/src/claude_args.dart';
import 'package:term/src/effort.dart';

// The launch `--effort` flag is the ONLY place a pane's effort is set, so the
// argument lists the term hands to `claude` are pinned here: the resolved
// OBSERVER_TERM_EFFORT level must reach the command line exactly, and a
// "no flag" resolution must leave `--effort` out entirely (never a silent
// fallback to xhigh).

/// The value following [flag] in [args], or null when [flag] is absent.
String? valueOf(List<String> args, String flag) {
  final i = args.indexOf(flag);
  return (i < 0 || i + 1 >= args.length) ? null : args[i + 1];
}

void main() {
  group('effortArgs', () {
    test('a level becomes --effort <level>', () {
      expect(effortArgs('xhigh'), ['--effort', 'xhigh']);
      expect(effortArgs('max'), ['--effort', 'max']);
    });
    test('null or empty means no flag', () {
      expect(effortArgs(null), isEmpty);
      expect(effortArgs(''), isEmpty);
    });
  });

  group('ptyClaudeArgs (XO + pty workers)', () {
    test('retain permission checks; effort and model when given', () {
      final a = ptyClaudeArgs(effort: 'xhigh', model: 'claude-opus-4-8');
      expect(a, isNot(contains('--' 'dangerously-skip-permissions')));
      expect(valueOf(a, '--effort'), 'xhigh');
      expect(valueOf(a, '--model'), 'claude-opus-4-8');
    });
    test('no effort level → no --effort flag at all', () {
      final a = ptyClaudeArgs(effort: null, model: null);
      expect(a, ['--dangerously-skip-permissions']);
    });
    test('empty model → no --model flag', () {
      final a = ptyClaudeArgs(effort: 'high', model: '');
      expect(a.contains('--model'), isFalse);
      expect(valueOf(a, '--effort'), 'high');
    });
  });

  group('headlessClaudeArgs (stream-json workers)', () {
    test('stream-json scaffold + the given effort', () {
      final a = headlessClaudeArgs(effort: 'xhigh', model: '');
      expect(a.sublist(0, 2), ['claude', '-p']);
      expect(valueOf(a, '--input-format'), 'stream-json');
      expect(valueOf(a, '--output-format'), 'stream-json');
      expect(a, contains('--verbose'));
      expect(a, isNot(contains('--' 'dangerously-skip-permissions')));
      expect(valueOf(a, '--effort'), 'xhigh');
      expect(a.contains('--model'), isFalse);
      expect(a.contains('--include-partial-messages'), isFalse);
    });
    test('empty effort → no --effort flag', () {
      expect(
        headlessClaudeArgs(effort: '', model: '').contains('--effort'),
        isFalse,
      );
    });
    test('model and partial when given', () {
      final a = headlessClaudeArgs(
        effort: 'medium',
        model: 'claude-sonnet-5',
        partial: true,
      );
      expect(valueOf(a, '--model'), 'claude-sonnet-5');
      expect(a, contains('--include-partial-messages'));
      expect(valueOf(a, '--effort'), 'medium');
    });
  });

  group('resolved env → command line (end to end)', () {
    List<String> pty(Map<String, String> env) =>
        ptyClaudeArgs(effort: resolveSpawnEffort(env, warn: (_) {}));
    List<String> headless(Map<String, String> env) => headlessClaudeArgs(
      effort: resolveSpawnEffort(env, warn: (_) {}) ?? '',
      model: '',
    );

    test('unset → --effort xhigh on both paths', () {
      expect(valueOf(pty({}), '--effort'), 'xhigh');
      expect(valueOf(headless({}), '--effort'), 'xhigh');
    });
    test('OBSERVER_TERM_EFFORT=off → no --effort on either path', () {
      const env = {'OBSERVER_TERM_EFFORT': 'off'};
      expect(pty(env).contains('--effort'), isFalse);
      expect(headless(env).contains('--effort'), isFalse);
    });
    test('OBSERVER_TERM_EFFORT=high → --effort high', () {
      const env = {'OBSERVER_TERM_EFFORT': 'high'};
      expect(valueOf(pty(env), '--effort'), 'high');
      expect(valueOf(headless(env), '--effort'), 'high');
    });
    test('ultracode never reaches the command line', () {
      const env = {'OBSERVER_TERM_EFFORT': 'ultracode'};
      expect(pty(env).contains('ultracode'), isFalse);
      expect(headless(env).contains('ultracode'), isFalse);
      expect(valueOf(pty(env), '--effort'), 'xhigh');
    });
  });

  test('the headless opening turn only reads the effort', () {
    expect(kHeadlessInitTurn, '/effort current');
  });
}
