/// Reads the broker bearer token from the broker's runtime dir
/// (`$NOSTROMO_REVIEW_OBSERVER_TERM_DIR`, default `~/.nostromo-review-term`) `/token`.
library;

import 'dart:io';

class BrokerAuth {
  static String? _cached;

  /// The broker's runtime dir. Honors `NOSTROMO_REVIEW_OBSERVER_TERM_DIR` so a per-session
  /// instance (setup.sh) that points its broker at a tagged dir still resolves
  /// the same token file the term reads. Falls back to `~/.nostromo-review-term`.
  static String _termDir() {
    final override = Platform.environment['NOSTROMO_REVIEW_OBSERVER_TERM_DIR'];
    if (override != null && override.isNotEmpty) return override;
    final home = Platform.environment['HOME'] ?? '~';
    return '$home/.nostromo-review-term';
  }

  /// Returns the bearer token, or null if the file is missing/empty.
  /// File is intentionally chmod 0600 by the broker.
  static Future<String?> readToken() async {
    if (_cached != null) return _cached;
    final file = File('${_termDir()}/token');
    if (!await file.exists()) return null;
    final raw = (await file.readAsString()).trim();
    if (raw.isEmpty) return null;
    _cached = raw;
    return raw;
  }

  static String tokenPathHint() => '${_termDir()}/token';

  static String? _cachedMint;

  /// The term-only **mint token** (`$NOSTROMO_REVIEW_OBSERVER_TERM_DIR/mint.token`, H11) that
  /// authorises the widen-direction pairing routes (mint / renew /
  /// control-window). The broker generates it (chmod 0600); the term process
  /// reads the file directly — it is deliberately NOT put in the pane env, so
  /// the controller model has no path to it. Returns null if the file is
  /// missing (an older broker) — the DOCKING panel then degrades to read-only.
  static Future<String?> readMintToken() async {
    if (_cachedMint != null) return _cachedMint;
    final file = File('${_termDir()}/mint.token');
    if (!await file.exists()) return null;
    final raw = (await file.readAsString()).trim();
    if (raw.isEmpty) return null;
    _cachedMint = raw;
    return raw;
  }

  static String mintTokenPathHint() => '${_termDir()}/mint.token';
}
