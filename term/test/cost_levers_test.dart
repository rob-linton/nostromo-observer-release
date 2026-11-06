import 'dart:convert';

import 'package:flutter_test/flutter_test.dart';
import 'package:term/src/claude_args.dart';
import 'package:term/src/cost_levers.dart';
import 'package:term/src/env.dart';

// The token-cost levers every launched `claude` gets (cost_levers.dart). The XO
// launches exactly as before except for the compaction window; crew sessions
// also get the lane-state hook, the chore subagent and the cost rules.

String? valueOf(List<String> args, String flag) {
  final i = args.indexOf(flag);
  return (i < 0 || i + 1 >= args.length) ? null : args[i + 1];
}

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
    test('every pane gets CLAUDE_CODE_AUTO_COMPACT_WINDOW, XO and crew', () {
      for (final ctl in [true, false]) {
        final env = buildEnvAllowlist(paneId: 'p', isController: ctl, env: const {});
        expect(env['CLAUDE_CODE_AUTO_COMPACT_WINDOW'], '500000');
      }
    });
    test('an explicit CLAUDE_CODE_AUTO_COMPACT_WINDOW in the term env wins', () {
      final env = buildEnvAllowlist(
          paneId: 'p', isController: false, env: const {'CLAUDE_CODE_AUTO_COMPACT_WINDOW': '700000'});
      expect(env['CLAUDE_CODE_AUTO_COMPACT_WINDOW'], '700000');
    });
    test('off leaves it unset', () {
      final env = buildEnvAllowlist(
          paneId: 'p', isController: false, env: const {'OBSERVER_TERM_COMPACT_WINDOW': 'off'});
      expect(env.containsKey('CLAUDE_CODE_AUTO_COMPACT_WINDOW'), isFalse);
    });
  });

  group('crew launch args', () {
    const root = '/opt/my harness';
    test('the XO (no harness root) launches exactly as before', () {
      expect(ptyClaudeArgs(effort: 'xhigh'),
          ['--effort', 'xhigh', ...kNoUltracodeArgs]);
    });
    test('a pty crew session: settings carry ultracode off + the lane-state hook', () {
      final args = ptyClaudeArgs(effort: 'xhigh', harnessRoot: root);
      final s = jsonDecode(valueOf(args, '--settings')!) as Map;
      expect(s['ultracode'], false);
      final cmd = s['hooks']['SessionStart'][0]['hooks'][0]['command'] as String;
      expect(s['hooks']['SessionStart'][0]['matcher'], 'startup|resume|clear|compact');
      expect(cmd, "python3 '/opt/my harness/bin/nostromo-lane-state.py'");
    });
    test('a crew session gets the chore subagent (sonnet, medium) and the cost rules', () {
      final args = headlessClaudeArgs(effort: 'xhigh', model: 'opus', harnessRoot: root);
      final agents = jsonDecode(valueOf(args, '--agents')!) as Map;
      expect(agents['chore']['model'], 'sonnet');
      expect(agents['chore']['effort'], 'medium');
      final rules = valueOf(args, '--append-system-prompt')!;
      expect(rules, contains('/opt/my harness/bin/nostromo-slice run -- <cmd>'));
      expect(rules, contains('/opt/my harness/bin/nostromo-review-pack.py'));
      expect(rules, contains('subagent_type `chore`'));
      expect(rules, contains('Load a skill only when the task needs it'));
      // The stream-json flags are still there.
      expect(args.take(7).toList(),
          ['claude', '-p', '--input-format', 'stream-json', '--output-format', 'stream-json', '--verbose']);
    });
    test('OBSERVER_TERM_CHORE_MODEL picks the model; off drops the agent and its rule', () {
      final a = headlessClaudeArgs(
          effort: '', model: '', harnessRoot: root, env: const {'OBSERVER_TERM_CHORE_MODEL': 'haiku'});
      expect((jsonDecode(valueOf(a, '--agents')!) as Map)['chore']['model'], 'haiku');
      final b = headlessClaudeArgs(
          effort: '', model: '', harnessRoot: root, env: const {'OBSERVER_TERM_CHORE_MODEL': 'off'});
      expect(b.contains('--agents'), isFalse);
      expect(b.contains('--append-system-prompt'), isTrue);
      final rules = valueOf(b, '--append-system-prompt')!;
      expect(rules, isNot(contains('chore')));
      expect(rules, contains('4. Keep your lane state file current'));
    });
    test('no harness root → no cost args (never broken paths)', () {
      final a = headlessClaudeArgs(effort: '', model: '');
      expect(a.contains('--agents'), isFalse);
      expect(a.contains('--append-system-prompt'), isFalse);
      expect(valueOf(a, '--settings'), kNoUltracodeSettings);
    });
    test('a quote in the harness path is shell-quoted', () {
      expect(shellQuote("/a/b'c"), r"'/a/b'\''c'");
    });
  });
}
