/// Reads the broker bearer token from `~/.nostromo-review-term/token`.
library;

import 'dart:io';

class BrokerAuth {
  static String? _cached;

  /// Returns the bearer token, or null if the file is missing/empty.
  /// File is intentionally chmod 0600 by the broker.
  static Future<String?> readToken() async {
    if (_cached != null) return _cached;
    final home = Platform.environment['HOME'];
    if (home == null) return null;
    final file = File('$home/.nostromo-review-term/token');
    if (!await file.exists()) return null;
    final raw = (await file.readAsString()).trim();
    if (raw.isEmpty) return null;
    _cached = raw;
    return raw;
  }

  static String tokenPathHint() {
    final home = Platform.environment['HOME'] ?? '~';
    return '$home/.nostromo-review-term/token';
  }
}
