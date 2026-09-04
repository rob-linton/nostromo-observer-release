/// The REAL [DockingApi] — talks to the broker's loopback pairing routes (§9.5,
/// §9.4.2 H3). Built strictly to the plan's HTTP contract; it does NOT depend on
/// w1's live broker or w2's Rust signatures. It is NOT yet wired into main.dart
/// (the app still runs on [FakeDockingApi]); this is the drop-in that replaces
/// the fake the moment the seams land — the panel + state machine are untouched.
///
/// Auth (H3 caller classes):
///   - widen routes (mint / renew / control-window) use the **term mint token**
///     `~/.nostromo-review-term/mint.token` — never the broker bearer the pane holds;
///   - list + revoke (deny direction) use the broker bearer.
///
/// nk1 is an INJECTED [DockingCodec] (default [StubDockingCodec]). In the shared
/// -crate design the broker mints (encodes) and returns the `code` string, so the
/// happy path never calls the codec; the seam is used only if the broker returns
/// raw parts (then [DockingCodec.encode]) or to locally PREVIEW/verify a code
/// (then [DockingCodec.decode]). When w2 publishes nostromo-wire's Dart port,
/// swap the ONE [DockingCodec] — no other change.
library;

import 'dart:convert';

import 'package:http/http.dart' as http;

import 'docking.dart';

/// The raw fields a Docking Code carries (§9.5 byte layout), for the codec seam.
class DockingCodeParts {
  final bool ipv6;
  final String addr;
  final int port;

  /// First 12 bytes of SHA-256 over the console SPKI DER (§9.5 `pin`).
  final List<int> pin;

  /// The 16-byte CSPRNG durable credential (§9.5 `cred`).
  final List<int> cred;
  final DockingScope scopeHint;

  const DockingCodeParts({
    required this.ipv6,
    required this.addr,
    required this.port,
    required this.pin,
    required this.cred,
    required this.scopeHint,
  });
}

/// Raised by a [DockingCodec] on a malformed code; [position] is the correctable
/// character offset (Bech32 error location) or null. The decoder never
/// auto-corrects a secret (§9.5).
class DockingCodecError implements Exception {
  final String message;
  final int? position;
  const DockingCodecError(this.message, {this.position});
  @override
  String toString() => 'DockingCodecError: $message'
      '${position != null ? ' at char $position' : ''}';
}

/// nk1 Bech32 encode/decode (§9.5). The real implementation is w2's
/// `nostromo-wire` (S3.1); this Dart seam is what the term binds to.
abstract interface class DockingCodec {
  /// Encode raw parts to the hyphenated nk1 string.
  String encode(DockingCodeParts parts);

  /// Decode an nk1 string (hyphens/spaces ignored) to its parts, or throw
  /// [DockingCodecError] with the correctable position.
  DockingCodeParts decode(String code);
}

/// Placeholder until w2 publishes nostromo-wire's Dart port (S3.1). It throws,
/// which is safe: [BrokerDockingApi]'s happy path uses the broker-returned
/// `code` string and never calls the codec, so mint/list/revoke work today.
class StubDockingCodec implements DockingCodec {
  const StubDockingCodec();
  static const _pending =
      'nk1 codec pending nostromo-wire (S3.1) — the broker returns the encoded '
      'code, so this path is not exercised until raw-parts minting is needed';
  @override
  String encode(DockingCodeParts parts) => throw const DockingCodecError(_pending);
  @override
  DockingCodeParts decode(String code) => throw const DockingCodecError(_pending);
}

/// [DockingApi] over the broker's HTTP pairing routes.
class BrokerDockingApi implements DockingApi {
  /// Broker base URL, e.g. `http://127.0.0.1:8912` (loopback only, §9.4.1).
  final String baseUrl;

  /// `~/.nostromo-review-term/mint.token` — the widen-route caller class (H3/H11).
  final String mintToken;

  /// The broker bearer — the deny-route caller class (list + revoke).
  final String bearerToken;

  final DockingCodec codec;
  final http.Client _client;

  BrokerDockingApi({
    required this.baseUrl,
    required this.mintToken,
    required this.bearerToken,
    this.codec = const StubDockingCodec(),
    http.Client? client,
  }) : _client = client ?? http.Client();

  Map<String, String> _headers(String token) => {
        'Authorization': 'Bearer $token',
        'Content-Type': 'application/json',
      };

  Uri _u(String path) => Uri.parse('$baseUrl$path');

  // ---- DockingApi ----------------------------------------------------------

  @override
  Future<DockingCode> mint({
    required DockingScope scope,
    required Duration validity,
  }) async {
    final res = await _client.post(
      _u('/pairing/keys'),
      headers: _headers(mintToken),
      body: jsonEncode({
        'scope': scope.name, // 'view' | 'control'
        'validity_secs': validity.inSeconds,
      }),
    );
    if (res.statusCode != 200) _throwForStatus(res, DockingErrorCode.mintRefused);
    final j = _json(res);
    // Shared-crate design: the broker returns the encoded nk1 `code`. If a
    // build instead returns raw parts, encode them through the injected codec.
    final code = (j['code'] as String?) ?? _encodeFromParts(j);
    return DockingCode(
      kid: (j['kid'] as String?) ?? '',
      code: code,
      fingerprintPhrase: (j['fingerprint_phrase'] as String?) ?? '',
      scope: _scope(j['scope']) ?? scope,
      unboundUntil: _time(j['unbound_until']) ?? validity.asDeadlineFrom(null),
    );
  }

  @override
  Future<DockingList> list() async {
    final res = await _client.get(_u('/pairing'), headers: _headers(bearerToken));
    if (res.statusCode != 200) _throwForStatus(res, DockingErrorCode.unknown);
    final j = _json(res);
    final codes = (j['codes'] as List?) ?? const [];
    final clients = (j['clients'] as List?) ?? const [];
    return DockingList(
      // Enrolment keys = codes not yet bound to a console.
      keys: [
        for (final c in codes.cast<Map<String, dynamic>>())
          if (c['bound_client'] == null)
            DockingKey(
              kid: (c['kid'] as String?) ?? '',
              label: (c['label'] as String?) ?? '',
              scope: _scope(c['scope']) ?? DockingScope.view,
              unboundUntil: _time(c['unbound_until']) ?? DateTime.now(),
            ),
      ],
      consoles: [
        for (final c in clients.cast<Map<String, dynamic>>())
          if ((c['revoked'] as bool?) != true)
            DockingConsole(
              clientId: (c['client_id'] as String?) ?? '',
              label: (c['label'] as String?) ?? '',
              scope: _scope(c['scope']) ?? DockingScope.view,
              lastIp: (c['last_ip'] as String?) ?? '',
              controlWindowUntil: _time(c['control_window_until']),
            ),
      ],
    );
  }

  @override
  Future<void> revokeKey(String kid) async {
    final res = await _client.delete(
      _u('/pairing/keys/${Uri.encodeComponent(kid)}'),
      headers: _headers(bearerToken),
    );
    if (res.statusCode != 200) _throwForStatus(res, DockingErrorCode.unknown);
  }

  @override
  Future<void> revokeConsole(String clientId) async {
    final res = await _client.delete(
      _u('/pairing/clients/${Uri.encodeComponent(clientId)}'),
      headers: _headers(bearerToken),
    );
    if (res.statusCode != 200) _throwForStatus(res, DockingErrorCode.unknown);
  }

  @override
  Future<void> renewConsole(String clientId) async {
    // Widen route — mint token, never a scope argument (§9.5).
    final res = await _client.post(
      _u('/pairing/clients/${Uri.encodeComponent(clientId)}/renew'),
      headers: _headers(mintToken),
    );
    if (res.statusCode != 200) _throwForStatus(res, DockingErrorCode.superseded);
  }

  @override
  Future<void> setControlWindow(String clientId, Duration window) async {
    // §9.4.2 H3: `POST /pairing/control-window {hours}` is SHIP-WIDE (no client
    // id in the route). `clientId` is accepted for interface parity but not sent
    // until w1 pins whether per-console windows exist (see worklog ambiguity).
    final res = await _client.post(
      _u('/pairing/control-window'),
      headers: _headers(mintToken),
      body: jsonEncode({'hours': window.inHours}),
    );
    if (res.statusCode != 200) _throwForStatus(res, DockingErrorCode.unknown);
  }

  // ---- helpers -------------------------------------------------------------

  Map<String, dynamic> _json(http.Response res) {
    if (res.body.isEmpty) return const {};
    final v = jsonDecode(res.body);
    return v is Map<String, dynamic> ? v : const {};
  }

  DockingScope? _scope(Object? v) => switch (v) {
        'control' => DockingScope.control,
        'view' => DockingScope.view,
        _ => null,
      };

  DateTime? _time(Object? v) =>
      v is String ? DateTime.tryParse(v)?.toLocal() : null;

  String _encodeFromParts(Map<String, dynamic> j) {
    final parts = j['parts'];
    if (parts is! Map<String, dynamic>) {
      throw const DockingError('mint returned no code and no parts',
          code: DockingErrorCode.unknown);
    }
    return codec.encode(DockingCodeParts(
      ipv6: (parts['ipv6'] as bool?) ?? false,
      addr: (parts['addr'] as String?) ?? '',
      port: (parts['port'] as num?)?.toInt() ?? 0,
      pin: ((parts['pin'] as List?) ?? const []).map((e) => (e as num).toInt()).toList(),
      cred: ((parts['cred'] as List?) ?? const []).map((e) => (e as num).toInt()).toList(),
      scopeHint: _scope(parts['scope']) ?? DockingScope.view,
    ));
  }

  /// Map a non-200 to a typed [DockingError], preferring the body's own
  /// `error`/`env_fix` so the panel shows the broker's exact copy (§9.5).
  Never _throwForStatus(http.Response res, DockingErrorCode fallback) {
    Map<String, dynamic> body;
    try {
      body = _json(res);
    } catch (_) {
      body = const {};
    }
    final err = (body['error'] as String?) ?? '';
    final envFix = (body['env_fix'] as String?) ?? (body['.env'] as String?);
    final code = switch ((res.statusCode, err)) {
      (410, _) => DockingErrorCode.credExpired,
      (429, _) => DockingErrorCode.rateLimited,
      (503, _) => DockingErrorCode.brokerUnreachable,
      (403, final e) when e.contains('bound') => DockingErrorCode.credBoundElsewhere,
      (403, final e) when e.contains('pin') => DockingErrorCode.pinMismatch,
      _ => fallback,
    };
    throw DockingError(
      err.isNotEmpty ? err : 'pairing request failed (${res.statusCode})',
      envFix: envFix,
      code: code,
    );
  }
}

extension _Deadline on Duration {
  /// A best-effort deadline when the broker omitted `unbound_until`.
  DateTime asDeadlineFrom(DateTime? from) => (from ?? DateTime.now()).add(this);
}
