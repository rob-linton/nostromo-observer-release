/// Spawn-time reasoning EFFORT for every `claude` the term launches.
///
/// Effort is set ONLY by the launch flag: every spawned pane — the XO
/// (role=controller pty) and every worker (pty or headless stream-json) —
/// starts `claude --effort <level>`. There is no session-mode inject on top of
/// it (the old `/effort ultracode` retry chain is gone), so the level resolved
/// here is the level the pane runs at for its whole life. Only the MODEL follows
/// the controller live (broker `model_relay.rs`); effort is never relayed.
/// (`/clear` keeps the launch level — verified live on claude 2.1.280 — so the
/// controller's context-overflow recovery does not re-assert it.)
///
/// Every launch also carries `--settings '{"ultracode":false}'`
/// (`kNoUltracodeArgs`, claude_args.dart), because an `"ultracode": true` in
/// ANY settings source would otherwise start the pane in ultracode despite
/// `--effort`.
///
/// One override sits outside this file: a `CLAUDE_CODE_EFFORT_LEVEL` in the
/// term's environment reaches every pane (env.dart passes the `CLAUDE_` prefix)
/// and claude lets it override `--effort`. Leave it unset.
///
/// The level comes from the repo-root `.env` lever [kSpawnEffortEnvVar]
/// (`OBSERVER_TERM_EFFORT`), which `term/startup.sh` exports into the term's
/// environment and every child term inherits. Kept pure and dependency-free
/// (the env is passed in, the warning sink is injectable) so every branch is
/// unit-testable — see `test/effort_test.dart`.
library;

import 'dart:io' show stderr;

/// The effort level used when nothing overrides it (and the fallback for an
/// unrecognised value).
const String kDefaultSpawnEffort = 'xhigh';

/// The levels the harness passes as `--effort` — the ones `claude --help` lists.
/// `ultracode` is deliberately NOT here. `claude` does accept it as an unlisted
/// `--effort` alias (since 2.1.203), which would switch ultracode on, but the
/// operator directive (2026-09-23) is xhigh with no ultracode — so asking for it
/// is refused like any other invalid value: warn and fall back to the default.
const Set<String> kValidSpawnEfforts = {
  'low',
  'medium',
  'high',
  'xhigh',
  'max',
};

/// The free ($0) opening turn a headless worker is sent at spawn, and again on
/// a genuine broker reconnect. A stream-json `claude` emits `system/init` only
/// AFTER its first stdin turn; with no turn the broker reports
/// `headless_state=starting` and `/tick` leaves a `starting` pane alone, so the
/// worker would never be briefed. `/effort current` only READS the effort — it
/// neither sets nor persists anything — so it is safe whatever level (or none)
/// is configured. Verified live on claude 2.1.280: `init` then `result:
/// success`, cost $0, settings.json unchanged.
const String kHeadlessInitTurn = '/effort current';

/// The repo-root `.env` lever that picks the spawn effort.
const String kSpawnEffortEnvVar = 'OBSERVER_TERM_EFFORT';

/// The retired lever, honoured for back-compat only when [kSpawnEffortEnvVar]
/// is unset: `OBSERVER_TERM_ULTRACODE=0` used to drop the `--effort` flag
/// entirely, and an existing `.env` carrying it must keep that meaning.
const String kLegacyUltracodeEnvVar = 'OBSERVER_TERM_ULTRACODE';

/// Values of [kSpawnEffortEnvVar] (after trim + lowercase) that mean "pass NO
/// `--effort` flag" — the pane then runs at the session/account default.
const Set<String> _kDisableValues = {
  '',
  '0',
  'false',
  'off',
  'no',
  'none',
  'default',
};

/// Values of the legacy [kLegacyUltracodeEnvVar] (after trim + lowercase) that
/// disabled it — and with it the `--effort` flag. Mirrors the old
/// `_ultracodeEnabled()` falsy set exactly.
const Set<String> _kLegacyFalsy = {'0', 'false', 'off', 'no', ''};

void _stderrWarn(String message) => stderr.writeln(message);

/// Resolve the `--effort` level a spawned `claude` should launch with, from
/// [env] (normally `Platform.environment`).
///
/// Returns the level to pass as `--effort <level>`, or `null` to pass NO
/// `--effort` flag at all (session/account default).
///
/// * [kSpawnEffortEnvVar] set → trimmed + lowercased, then:
///   * a disable value (`""`, `0`, `false`, `off`, `no`, `none`, `default`)
///     → `null`;
///   * a valid level (`low`, `medium`, `high`, `xhigh`, `max`) → that level;
///   * anything else — including `ultracode`, refused on purpose (operator
///     directive: no ultracode) — → a one-line warning via [warn] and
///     [kDefaultSpawnEffort].
/// * [kSpawnEffortEnvVar] unset → legacy back-compat: the retired
///   [kLegacyUltracodeEnvVar] set to a falsy value (`0`, `false`, `off`, `no`,
///   `""`) → `null` (it used to drop the flag); otherwise
///   [kDefaultSpawnEffort].
///
/// [warn] defaults to writing to stderr; tests inject a collector.
String? resolveSpawnEffort(
  Map<String, String> env, {
  void Function(String message)? warn,
}) {
  final raw = env[kSpawnEffortEnvVar];
  if (raw != null) {
    final v = raw.trim().toLowerCase();
    if (_kDisableValues.contains(v)) return null;
    if (kValidSpawnEfforts.contains(v)) return v;
    (warn ?? _stderrWarn)(
      '[term] $kSpawnEffortEnvVar="$raw" is not a valid --effort level '
      '(expected one of ${kValidSpawnEfforts.join('|')}, or '
      'off/none/default to pass no flag) — falling back to '
      '$kDefaultSpawnEffort',
    );
    return kDefaultSpawnEffort;
  }
  final legacy = env[kLegacyUltracodeEnvVar];
  if (legacy != null && _kLegacyFalsy.contains(legacy.trim().toLowerCase())) {
    return null;
  }
  return kDefaultSpawnEffort;
}
