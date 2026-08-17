/// Persists a small list of recently-picked worker cwds at
/// `$NOSTROMO_REVIEW_OBSERVER_TERM_DIR/recent.json` (default `~/.nostromo-review-term/recent.json`).
/// Most-recent-first; capped to 10 entries.
library;

import 'dart:convert';
import 'dart:io';

class RecentPaths {
  static const _maxEntries = 10;

  static File _file() {
    // Honor NOSTROMO_REVIEW_OBSERVER_TERM_DIR so a per-session instance keeps its own list.
    final override = Platform.environment['NOSTROMO_REVIEW_OBSERVER_TERM_DIR'];
    final dir = (override != null && override.isNotEmpty)
        ? override
        : '${Platform.environment['HOME'] ?? '/tmp'}/.nostromo-review-term';
    return File('$dir/recent.json');
  }

  static Future<List<String>> load() async {
    try {
      final f = _file();
      if (!await f.exists()) return [];
      final raw = await f.readAsString();
      final list = (jsonDecode(raw) as List).cast<String>();
      return list;
    } catch (_) {
      return [];
    }
  }

  static Future<void> push(String cwd) async {
    final list = await load();
    list.remove(cwd);
    list.insert(0, cwd);
    final trimmed = list.take(_maxEntries).toList();
    final f = _file();
    await f.parent.create(recursive: true);
    await f.writeAsString(jsonEncode(trimmed));
  }
}
