/// The `claude` command lines the term spawns — the XO / pty workers and the
/// headless (stream-json) workers — built as pure functions so the launch flags
/// (above all `--effort`, the ONLY place effort is set) are unit-testable. See
/// `test/claude_args_test.dart`.
library;

import 'cost_levers.dart';

/// `--effort <level>`, or nothing when [level] is null/empty (no flag = the
/// session/account default). [level] is the resolved OBSERVER_TERM_EFFORT
/// value from `resolveSpawnEffort` (effort.dart).
List<String> effortArgs(String? level) =>
    (level == null || level.isEmpty) ? const [] : ['--effort', level];

/// Inline flag-settings that force ultracode OFF, passed as `--settings`.
///
/// claude turns ultracode on at session start if ANY settings source holds
/// `"ultracode": true` — and that beats `--effort xhigh`. Flag settings outrank
/// user / project / local settings and merge with them (every other key the
/// host sets still applies), so this keeps a pane at its `--effort` level even
/// on a host whose settings.json carries a leftover `"ultracode": true`.
/// Verified live on claude 2.1.280: `--effort xhigh` with a settings file
/// holding `"ultracode": true` starts in ultracode; adding this flag starts it
/// at xhigh with the custom status line intact. (Only managed/policy settings
/// outrank it.) Operator directive 2026-09-23: xhigh, no ultracode.
const String kNoUltracodeSettings = '{"ultracode":false}';

/// `--settings {"ultracode":false}` — see [kNoUltracodeSettings].
const List<String> kNoUltracodeArgs = ['--settings', kNoUltracodeSettings];

/// Arguments for an interactive pty `claude` (the XO and any pty worker).
/// Both roles retain the normal permission checks. [model] is the inherited `/model` arg
/// for a broker-spawned worker; null/empty → no `--model` (account default).
///
/// [harnessRoot] non-null marks a crew session: its `--settings` also carry the
/// lane-state hook and it gets the cost arguments (cost_levers.dart). The XO
/// passes null and launches exactly as before.
List<String> ptyClaudeArgs({
  String? effort,
  String? model,
  String? harnessRoot,
  Map<String, String> env = const {},
}) => [
  ...effortArgs(effort),
  ...crewSettingsArgs(harnessRoot),
  if (model != null && model.isNotEmpty) ...['--model', model],
  ...crewCostArgs(harnessRoot, env),
];

/// `--settings` for a launch: [kNoUltracodeArgs] for the XO, and for a crew
/// session the same JSON plus the lane-state SessionStart hook.
List<String> crewSettingsArgs(String? harnessRoot) => harnessRoot == null
    ? kNoUltracodeArgs
    : ['--settings', spawnSettingsJson(harnessRoot: harnessRoot)];

/// perl one-liner equivalent of util-linux `setsid`: start a new session (so
/// the process leads its own process group) and exec the command IN PLACE (so
/// the spawned pid IS claude). macOS has no `setsid` binary but ships perl —
/// without this every headless worker on a Mac failed to start and sat at
/// `starting` forever. Verified 2026-09-24: pid == pgid == spawned pid.
const String kPerlSetsid =
    r'use POSIX qw(setsid); setsid(); exec { $ARGV[0] } @ARGV '
    r'or die "exec $ARGV[0]: $!\n";';

/// The session-leader launcher for a headless worker: `setsid <args>` where it
/// exists (Linux), else `/usr/bin/perl -e <kPerlSetsid> <args>` (macOS).
(String, List<String>) sessionLeaderCommand(
  List<String> args, {
  required bool hasSetsid,
}) => hasSetsid
    ? ('setsid', args)
    : ('/usr/bin/perl', ['-e', kPerlSetsid, ...args]);

/// Arguments for a headless stream-json worker `claude` (everything after the
/// session-leader wrapper — see [sessionLeaderCommand]). [effort] / [model] empty → the flag is omitted.
/// [partial] turns on token-by-token deltas (the visible worker only).
List<String> headlessClaudeArgs({
  required String effort,
  required String model,
  bool partial = false,
  String? harnessRoot,
  Map<String, String> env = const {},
}) => [
  'claude',
  '-p',
  '--input-format',
  'stream-json',
  '--output-format',
  'stream-json',
  '--verbose',
  ...effortArgs(effort),
  ...crewSettingsArgs(harnessRoot),
  if (model.isNotEmpty) ...['--model', model],
  if (partial) '--include-partial-messages',
  ...crewCostArgs(harnessRoot, env),
];
