/// Pure helpers for the XO's start-time `/harness-news` inject (main.dart
/// `_maybeInjectHarnessNews`; tests in `test/harness_news_test.dart`).
///
/// On its first ready after launch, the controller term asks
/// `bin/nostromo-harness-news.py pending --count` how many operator policy
/// orders (`Documentation/harness/news/`) this instance has not applied. Only
/// when that is above 0 does it type `/harness-news` into the XO, once per
/// launch. The XO then applies and acks each entry.
library;

/// The slash command the term types into the XO.
const String kHarnessNewsCommand = '/harness-news';

/// Whether the inject is on: `OBSERVER_TERM_HARNESS_NEWS` unset → on;
/// `0` / `false` / `off` / `no` / empty → off; anything else → on.
bool harnessNewsEnabled(Map<String, String> env) {
  final v = env['OBSERVER_TERM_HARNESS_NEWS'];
  if (v == null) return true;
  final t = v.trim().toLowerCase();
  return !(t.isEmpty || t == '0' || t == 'false' || t == 'off' || t == 'no');
}

/// The pending count from `pending --count` stdout, or 0 when it is not a
/// non-negative integer (a broken script never triggers an inject).
int parsePendingCount(String stdout) {
  final n = int.tryParse(stdout.trim());
  return (n == null || n < 0) ? 0 : n;
}
