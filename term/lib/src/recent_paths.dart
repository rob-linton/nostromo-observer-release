/// Review-only persistence in ~/.observer-term-review/recent.json.
library;

import 'dart:convert';
import 'dart:io';

import 'review_config.dart';

class RecentPaths {
  static const _maxEntries = 10;

  static File _file() {
    return File('$reviewDirectory/recent.json');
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
