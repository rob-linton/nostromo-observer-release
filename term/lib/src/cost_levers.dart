/// Token-cost levers the term applies when it launches `claude`, for every
/// project the fleet runs (pure functions; `test/cost_levers_test.dart`).
///
/// Cost is roughly calls × context: 97% of the fleet's tokens on 2026-11-04 were
/// cache reads of each session's whole context. Why each lever exists and what it
/// was measured to save: Documentation/harness/loop-rationale.md, "Token cost".
///
/// - Every session (XO and crew) compacts at a lower ceiling:
///   `CLAUDE_CODE_AUTO_COMPACT_WINDOW`, from `OBSERVER_TERM_COMPACT_WINDOW`.
/// - Crew sessions also get: a SessionStart hook that re-injects the lane's own
///   state file after a compaction (`bin/nostromo-lane-state.py`), a `chore`
///   subagent on a cheaper model (`OBSERVER_TERM_CHORE_MODEL`), and five short
///   cost rules appended to the system prompt.
library;

import 'dart:convert';

/// Default compaction window, in tokens. 500K since 2026-11-06: the operator's
/// measured setting (lane context −45 %, spend per merged PR −20 % vs the
/// 1M default, with half the compactions of 300K, and each compaction re-loads
/// the lane's skills). Simulated earlier: 300K saved 26 % with ~10 compactions
/// per lane per day.
const int kDefaultCompactWindow = 500000;

/// Bounds Claude Code accepts for CLAUDE_CODE_AUTO_COMPACT_WINDOW.
const int kMinCompactWindow = 100000;
const int kMaxCompactWindow = 1000000;

/// The compaction window to set, or null to leave Claude Code's default.
/// `OBSERVER_TERM_COMPACT_WINDOW`: unset/empty → [kDefaultCompactWindow];
/// `off` / `0` / `default` → null; a number in [kMinCompactWindow,
/// kMaxCompactWindow] → that number; anything else → the default (a typo never
/// silently turns the lever off).
int? resolveCompactWindow(Map<String, String> env) {
  final raw = (env['OBSERVER_TERM_COMPACT_WINDOW'] ?? '').trim().toLowerCase();
  if (raw.isEmpty) return kDefaultCompactWindow;
  if (raw == 'off' || raw == '0' || raw == 'default') return null;
  final n = int.tryParse(raw);
  if (n == null || n < kMinCompactWindow || n > kMaxCompactWindow) {
    return kDefaultCompactWindow;
  }
  return n;
}

/// Environment additions for any `claude` the term launches. An explicit
/// `CLAUDE_CODE_AUTO_COMPACT_WINDOW` in the term's own environment wins (it is
/// already passed through by the env allowlist).
Map<String, String> compactEnv(Map<String, String> env) {
  if (env.containsKey('CLAUDE_CODE_AUTO_COMPACT_WINDOW')) return const {};
  final w = resolveCompactWindow(env);
  return w == null ? const {} : {'CLAUDE_CODE_AUTO_COMPACT_WINDOW': '$w'};
}

/// Single-quote [s] for a POSIX shell (hook commands run through one).
String shellQuote(String s) => "'${s.replaceAll("'", r"'\''")}'";

/// Inline `--settings` JSON. Always forces ultracode off (claude_args.dart
/// kNoUltracodeSettings). For a crew session ([harnessRoot] non-null) it also
/// adds the SessionStart hook that re-injects the lane's state file after a
/// start, resume, /clear or compaction. Flag-settings hooks run alongside the
/// project's own hooks.
String spawnSettingsJson({String? harnessRoot}) {
  final m = <String, Object>{'ultracode': false};
  if (harnessRoot != null) {
    m['hooks'] = {
      'SessionStart': [
        {
          'matcher': 'startup|resume|clear|compact',
          'hooks': [
            {
              'type': 'command',
              'command':
                  'python3 ${shellQuote('$harnessRoot/bin/nostromo-lane-state.py')}',
            },
          ],
        },
      ],
    };
  }
  return jsonEncode(m);
}

/// The `chore` subagent definition (`--agents` JSON), or null when
/// `OBSERVER_TERM_CHORE_MODEL` is `off`. Default model `sonnet`, effort medium:
/// for mechanical work only; implementation, planning and review gates stay on
/// the lane's own model.
String? choreAgentsJson(Map<String, String> env) {
  final model = (env['OBSERVER_TERM_CHORE_MODEL'] ?? '').trim();
  if (model.toLowerCase() == 'off') return null;
  return jsonEncode({
    'chore': {
      'description':
          'Mechanical work that needs care but not deep judgment: rebases and '
              'merge conflicts with an obvious resolution, PR bodies, evidence and '
              'log collection, searches across the tree, renames. Not for '
              'implementation, planning or review gates.',
      'prompt':
          'You are a chore subagent of a NOSTROMO crew lane. Do exactly the '
              'mechanical task you are given, verify the outcome (git log, file '
              'bytes, exit codes), and report briefly: what you did, the evidence, '
              'and anything that needed a judgment you did not make. When a '
              'conflict or a result is ambiguous, stop and report instead of '
              'guessing. Never run sudo in any form. In a shared working tree '
              'never run git reset --hard, git checkout -- ., git stash drop or '
              'git clean.',
      'model': model.isEmpty ? 'sonnet' : model,
      'effort': 'medium',
    },
  });
}

/// The cost rules appended to every crew session's system prompt. Short on
/// purpose: they are re-read on every call. [chore] false (the `chore` agent
/// is off) drops the rule that names it, so no lane asks for a missing agent.
String costRules(String harnessRoot, {bool chore = true}) {
  final slice = '$harnessRoot/bin/nostromo-slice';
  final pack = '$harnessRoot/bin/nostromo-review-pack.py';
  final rules = [
    'Never let one tool call block longer than 4 minutes. Run builds, test '
        'suites and remote runs as `$slice run -- <cmd>` with the Bash timeout '
        'at 300000; on exit 75 call `$slice wait <id>`. Never poll with sleep or '
        'until loops.',
    'Before running review gates on a commit, build its review pack once: '
        '`python3 $pack --plan <plan>`, and put the pack path first in each gate '
        "subagent's prompt. The gate still follows its own procedure. A re-run "
        "after a FAIL also gets the previous findings and the fix's diff range, "
        'so it checks those first.',
    if (chore)
      'Use subagent_type `chore` for mechanical work (rebases, merges, PR '
          'bodies, evidence collection, searches). Keep implementation, planning '
          'and review gates on your own model.',
    'Brief subagents with the file:line anchors and paths you already know, '
        'and name only the skills they need. Load a skill only when the task '
        'needs it: its whole body stays in context for every later call. Filter '
        'command output before it lands (`| tail -n 40`, `grep -m 20`); Read '
        'large files with offset and limit.',
    'Keep your lane state file current (its path is printed at session '
        'start). It is re-injected after every compaction.',
  ];
  final numbered = [
    for (var i = 0; i < rules.length; i++) '${i + 1}. ${rules[i]}',
  ];
  return 'NOSTROMO cost rules (the harness adds these to every crew session; '
      'each call re-reads your whole context, so fewer and smaller calls are the '
      'saving):\n${numbered.join('\n')}';
}

/// Extra launch arguments for a crew session: the chore subagent and the cost
/// rules. Empty when [harnessRoot] is null (the XO, or a term whose harness
/// root could not be found).
List<String> crewCostArgs(String? harnessRoot, Map<String, String> env) {
  if (harnessRoot == null) return const [];
  final agents = choreAgentsJson(env);
  return [
    if (agents != null) ...['--agents', agents],
    '--append-system-prompt',
    costRules(harnessRoot, chore: agents != null),
  ];
}
