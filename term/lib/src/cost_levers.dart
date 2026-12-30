/// Resolve the compaction window for optional live sessions.
library;

/// Default compaction window, in tokens.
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
