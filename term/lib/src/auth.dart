/// Broker credentials are only available in an explicit loopback build.
library;

import 'dart:io';

import 'review_config.dart';

class BrokerAuth {
  static String? _cached;

  /// Returns the bearer token, or null if the file is missing/empty.
  /// File is intentionally chmod 0600 by the broker.
  static Future<String?> readToken() async {
    if (!brokerEnabled) return null;
    if (_cached != null) return _cached;
    final file = File('$reviewDirectory/token');
    if (!await file.exists()) return null;
    final raw = (await file.readAsString()).trim();
    if (raw.isEmpty) return null;
    _cached = raw;
    return raw;
  }

  static String tokenPathHint() => '$reviewDirectory/token';

  static String? _cachedMint;

  /// The term-only **mint token** (`~/.observer-term-review/mint.token`, H11) that
  /// authorises the widen-direction pairing routes (mint / renew /
  /// control-window). The broker generates it (chmod 0600); the term process
  /// reads the file directly — it is deliberately NOT put in the pane env, so
  /// the controller model has no path to it. Returns null if the file is
  /// missing (an older broker) — the DOCKING panel then degrades to read-only.
  static Future<String?> readMintToken() async {
    if (!brokerEnabled) return null;
    if (_cachedMint != null) return _cachedMint;
    final file = File('$reviewDirectory/mint.token');
    if (!await file.exists()) return null;
    final raw = (await file.readAsString()).trim();
    if (raw.isEmpty) return null;
    _cachedMint = raw;
    return raw;
  }

  static String mintTokenPathHint() => '$reviewDirectory/mint.token';
}
