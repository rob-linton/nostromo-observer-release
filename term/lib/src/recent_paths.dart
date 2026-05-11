/// Persists a small list of recently-picked worker cwds at
/// `~/.nostromo-review-term/recent.json`. Most-recent-first; capped to 10 entries.
library;

import 'dart:convert';
import 'dart:io';

class RecentPaths {
  static const _maxEntries = 10;

  static File _file() {
    final home = Platform.environment['HOME'] ?? '/tmp';
    return File('$home/.nostromo-review-term/recent.json');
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
