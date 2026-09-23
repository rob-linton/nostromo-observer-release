/// The `claude` command lines the term spawns — the XO / pty workers and the
/// headless (stream-json) workers — built as pure functions so the launch flags
/// (above all `--effort`, the ONLY place effort is set) are unit-testable. See
/// `test/claude_args_test.dart`.
library;

/// `--effort <level>`, or nothing when [level] is null/empty (no flag = the
/// session/account default). [level] is the resolved OBSERVER_TERM_EFFORT
/// value from `resolveSpawnEffort` (effort.dart).
List<String> effortArgs(String? level) =>
    (level == null || level.isEmpty) ? const [] : ['--effort', level];

/// Arguments for an interactive pty `claude` (the XO and any pty worker).
/// Both roles retain the normal permission checks. [model] is the inherited `/model` arg
/// for a broker-spawned worker; null/empty → no `--model` (account default).
List<String> ptyClaudeArgs({String? effort, String? model}) => [
  ...effortArgs(effort),
  if (model != null && model.isNotEmpty) ...['--model', model],
];

/// Arguments for a headless stream-json worker `claude` (everything after the
/// `setsid` wrapper). [effort] / [model] empty → the flag is omitted.
/// [partial] turns on token-by-token deltas (the visible worker only).
List<String> headlessClaudeArgs({
  required String effort,
  required String model,
  bool partial = false,
}) => [
  'claude',
  '-p',
  '--input-format',
  'stream-json',
  '--output-format',
  'stream-json',
  '--verbose',
  ...effortArgs(effort),
  if (model.isNotEmpty) ...['--model', model],
  if (partial) '--include-partial-messages',
];
