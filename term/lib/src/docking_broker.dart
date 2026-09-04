/// The REAL [DockingApi] — talks to the broker's loopback pairing routes,
/// ground-truthed against the LANDED S3.2b contract (broker/src/routes.rs
/// `pairing_*` handlers + broker/src/pairing.rs on main @ 33420ba), NOT a
/// summary. Wired into main.dart at S3.5; the panel + state machine are
/// unchanged from the fake path.
///
/// Landed-contract facts that shape this client (corrected from my earlier
/// banked assumptions):
///   - the widen routes (mint / renew / control-window) and `GET /pairing`
///     return **HTTP 200 with `{ok: bool, ...}`** — a failure is `ok:false`
///     inside a 200, NOT a non-2xx status (only auth failure is a 401, and the
///     bridge-only `consume` uses real 4xx). So success is the `ok` field.
///   - the mint `.env` fix key is **`fix`** (not `env_fix`).
///   - control-window is **per-client**: `POST /pairing/control-window
///     {client_id, hours}` (hours 0 = close).
///   - all timestamps are **epoch-ms integers** (`unbound_until`,
///     `control_window_until`, `expires_at`), NOT rfc3339 strings.
///   - `Scope` serialises lowercase `view|control|xo`.
///   - mint/renew return the broker-encoded nk1 `code` string (the broker owns
///     `nostromo_wire::encode`); the term never encodes, so [DockingCodec] stays
///     a stub for the ship side.
///
/// Auth (H3 caller classes): mint/renew/control-window use the **term mint
/// token** (`$NOSTROMO_REVIEW_OBSERVER_TERM_DIR/mint.token`); list + revoke use the broker
/// bearer.
library;

import 'dart:convert';

import 'package:http/http.dart' as http;

import 'docking.dart';

/// The raw fields a Docking Code carries (§9.5 byte layout), for the codec seam.
class DockingCodeParts {
  final bool ipv6;
  final String addr;
  final int port;
  final List<int> pin;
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
/// character offset (Bech32 error location) or null (§9.5 — never auto-corrects).
class DockingCodecError implements Exception {
  final String message;
  final int? position;
  const DockingCodecError(this.message, {this.position});
  @override
  String toString() => 'DockingCodecError: $message'
      '${position != null ? ' at char $position' : ''}';
}

/// nk1 Bech32 encode/decode (§9.5). The real implementation is w2's
/// `nostromo-wire` — which is **Rust-only** (no Dart port). The ship-side term
/// displays the broker-returned `code` and never encodes/decodes, so this seam
/// is defensive: exercised only if a build ever returns raw parts.
abstract interface class DockingCodec {
  String encode(DockingCodeParts parts);
  DockingCodeParts decode(String code);
}

/// Placeholder — `nostromo-wire` has no Dart port and the ship-side happy path
/// never calls the codec (the broker returns the encoded `code`), so this
/// throwing stub is the permanent ship-side implementation.
class StubDockingCodec implements DockingCodec {
  const StubDockingCodec();
  static const _pending =
      'nk1 codec is Rust-only (nostromo-wire); the broker returns the encoded '
      'code, so the ship-side term never encodes/decodes';
  @override
  String encode(DockingCodeParts parts) => throw const DockingCodecError(_pending);
  @override
  DockingCodeParts decode(String code) => throw const DockingCodecError(_pending);
}

/// [DockingApi] over the broker's HTTP pairing routes.
class BrokerDockingApi implements DockingApi {
  /// Broker base URL, e.g. `http://127.0.0.1:8912` (loopback only, §9.4.1).
  final String baseUrl;

  /// `$NOSTROMO_REVIEW_OBSERVER_TERM_DIR/mint.token` — the widen-route caller class (H3/H11).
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
        'scope': scope.name, // Scope serialises lowercase view|control
        'validity_secs': validity.inSeconds,
      }),
    );
    final j = _okBody(res, fallback: DockingErrorCode.mintRefused);
    // The broker returns the encoded nk1 `code`; the raw-parts fallback is dead
    // (kept defensively — would only fire if a build omitted `code`).
    final code = (j['code'] as String?) ?? _encodeFromParts(j);
    return DockingCode(
      kid: (j['kid'] as String?) ?? '',
      code: code,
      fingerprintPhrase: (j['fingerprint_phrase'] as String?) ?? '',
      scope: _scope(j['scope']) ?? scope,
      // The mint response omits unbound_until; the code is valid for `validity`.
      unboundUntil: _time(j['unbound_until']) ?? DateTime.now().add(validity),
    );
  }

  @override
  Future<DockingList> list() async {
    final res = await _client.get(_u('/pairing'), headers: _headers(bearerToken));
    final j = _okBody(res, fallback: DockingErrorCode.unknown);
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
    // `ok:false` here just means the kid was already gone — idempotent success.
    _requireHttpOk(res);
  }

  @override
  Future<void> revokeConsole(String clientId) async {
    final res = await _client.delete(
      _u('/pairing/clients/${Uri.encodeComponent(clientId)}'),
      headers: _headers(bearerToken),
    );
    _requireHttpOk(res);
  }

  @override
  Future<void> renewConsole(String clientId) async {
    // Widen route — mint token, never a scope argument (§9.5).
    final res = await _client.post(
      _u('/pairing/clients/${Uri.encodeComponent(clientId)}/renew'),
      headers: _headers(mintToken),
    );
    _okBody(res, fallback: DockingErrorCode.superseded);
  }

  @override
  Future<void> setControlWindow(String clientId, Duration window) async {
    // Landed contract: per-client, client_id in the BODY (hours 0 = close).
    final res = await _client.post(
      _u('/pairing/control-window'),
      headers: _headers(mintToken),
      body: jsonEncode({'client_id': clientId, 'hours': window.inHours}),
    );
    _okBody(res, fallback: DockingErrorCode.unknown);
  }

  // ---- helpers -------------------------------------------------------------

  Map<String, dynamic> _decode(http.Response res) {
    if (res.body.isEmpty) return const {};
    final v = jsonDecode(res.body);
    return v is Map<String, dynamic> ? v : const {};
  }

  /// The widen/list routes answer 200 with `{ok: bool}`; only auth fails with a
  /// non-2xx. Throw on either, preferring the body's own `error`/`fix`.
  Map<String, dynamic> _okBody(http.Response res, {required DockingErrorCode fallback}) {
    if (res.statusCode < 200 || res.statusCode >= 300) {
      _throwHttp(res, fallback);
    }
    final j = _decode(res);
    if (j['ok'] == false) {
      final err = (j['error'] as String?) ?? 'pairing request failed';
      final fix = (j['fix'] as String?) ?? (j['env_fix'] as String?);
      throw DockingError(err, envFix: fix, code: _codeFor(err, res.statusCode, fallback));
    }
    return j;
  }

  /// Revoke tolerates `ok:false` (item already gone); only a transport/auth
  /// failure is an error.
  void _requireHttpOk(http.Response res) {
    if (res.statusCode < 200 || res.statusCode >= 300) {
      _throwHttp(res, DockingErrorCode.unknown);
    }
  }

  Never _throwHttp(http.Response res, DockingErrorCode fallback) {
    final j = _decode(res);
    final err = (j['error'] as String?) ??
        'pairing request failed (${res.statusCode})';
    throw DockingError(err,
        envFix: (j['fix'] as String?) ?? (j['env_fix'] as String?),
        code: _codeFor(err, res.statusCode, fallback));
  }

  DockingErrorCode _codeFor(String err, int status, DockingErrorCode fallback) {
    if (err.contains('cred-expired')) return DockingErrorCode.credExpired;
    if (err.contains('bound-elsewhere')) return DockingErrorCode.credBoundElsewhere;
    if (err.contains('pin')) return DockingErrorCode.pinMismatch;
    return switch (status) {
      410 => DockingErrorCode.credExpired,
      429 => DockingErrorCode.rateLimited,
      503 => DockingErrorCode.brokerUnreachable,
      _ => fallback,
    };
  }

  DockingScope? _scope(Object? v) => switch (v) {
        'control' => DockingScope.control,
        // An `xo`-scoped record is super-control; show it as CONTROL (the panel
        // mints only view/control, but the CLI can mint xo).
        'xo' => DockingScope.control,
        'view' => DockingScope.view,
        _ => null,
      };

  /// Landed contract: timestamps are epoch-ms integers. Accept a string too
  /// (defensive), and treat 0/absent as null.
  DateTime? _time(Object? v) {
    if (v is num) {
      final ms = v.toInt();
      return ms > 0 ? DateTime.fromMillisecondsSinceEpoch(ms) : null;
    }
    if (v is String) return DateTime.tryParse(v)?.toLocal();
    return null;
  }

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
}
