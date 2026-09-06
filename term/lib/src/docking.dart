/// DOCKING panel data model + pairing surface (H11 / §9.7).
///
/// The DOCKING panel (XO window only) mints a **Docking Code** so a Flag Bridge
/// console can dial into this ship over WireGuard. The panel is built against a
/// [DockingApi], so it runs against a fake in the S3.6 widget tests and against
/// the real broker in the app: S3.5 has landed — `broker/src/pairing.rs` serves
/// the mint/renew/list/revoke routes and `nostromo-wire` encodes the nk1 code —
/// and `BrokerDockingApi` (`docking_broker.dart`) is the wired implementation.
///
/// The term NEVER encodes a Docking Code: the broker mints the nk1 string and
/// the panel only displays it. So this model carries the broker's opaque `code`
/// and `fingerprintPhrase` strings, not a codec.
library;

/// The authority a console gets when it consumes a code (§9.5).
enum DockingScope { view, control }

extension DockingScopeLabel on DockingScope {
  String get label => this == DockingScope.view ? 'VIEW' : 'CONTROL';
}

/// A freshly minted, not-yet-consumed Docking Code.
class DockingCode {
  /// Broker key id for the enrolment key this code carries.
  final String kid;

  /// The human, hyphenated nk1 string as the broker produced it.
  final String code;

  /// The five-word console-identity fingerprint phrase (§9.5, H2).
  final String fingerprintPhrase;
  final DockingScope scope;

  /// When an unconsumed code expires (default 10 min, max 24 h, §9.4.2 H3).
  final DateTime unboundUntil;

  const DockingCode({
    required this.kid,
    required this.code,
    required this.fingerprintPhrase,
    required this.scope,
    required this.unboundUntil,
  });
}

/// An enrolment key that has been minted but not yet consumed by a console.
class DockingKey {
  final String kid;
  final String label;
  final DockingScope scope;
  final DateTime unboundUntil;
  const DockingKey({
    required this.kid,
    required this.label,
    required this.scope,
    required this.unboundUntil,
  });
}

/// A paired console — a client that consumed a code and can dial in.
class DockingConsole {
  final String clientId;
  final String label;
  final DockingScope scope;
  final String lastIp;

  /// When the control window closes; null = no open control window (§9.4.2 H3).
  final DateTime? controlWindowUntil;

  const DockingConsole({
    required this.clientId,
    required this.label,
    required this.scope,
    required this.lastIp,
    this.controlWindowUntil,
  });
}

/// The enrolment keys and paired consoles the panel lists.
class DockingList {
  final List<DockingKey> keys;
  final List<DockingConsole> consoles;
  const DockingList({this.keys = const [], this.consoles = const []});
}

/// The distinct pairing failures §9.5 names, so the panel can render exact copy
/// rather than a generic message. Most are console-side (the broker's `/pair`
/// path); the ship-side panel surfaces them from list/renew responses.
enum DockingErrorCode {
  /// A leaked code was paired by a different console first (§9.5, `403`).
  credBoundElsewhere,

  /// The unbound code's validity elapsed before it was consumed (`410`).
  credExpired,

  /// The presented SPKI did not hash to the pinned value (`403`).
  pinMismatch,

  /// The per-peer `/pair` rate limit tripped (`429`).
  rateLimited,

  /// A renew (or revoke) killed the printed code (§9.5, "code superseded").
  superseded,

  /// The bridge could not reach the broker (peer cache stale) — `Degraded`,
  /// never a revoke (H9's `503 broker-unreachable`).
  brokerUnreachable,

  /// Mint refused for a config reason; [DockingError.envFix] carries the fix.
  mintRefused,

  unknown,
}

/// Thrown when a docking operation is refused. [envFix] is the broker's verbatim
/// `.env` fix (`BRIDGE_BIND=<wg-ip>:892N` + `BRIDGE_PASS`), shown to the operator
/// so the panel error copy is exactly the broker's, not a paraphrase (§9.5, H11).
class DockingError implements Exception {
  final String message;
  final String? envFix;
  final DockingErrorCode? code;
  const DockingError(this.message, {this.envFix, this.code});
  @override
  String toString() => 'DockingError: $message';
}

/// The pairing surface the DOCKING panel needs. [FakeDockingApi] implements it
/// for tests today; a `BrokerDockingApi` (reads `~/.nostromo-review-term/mint.token`
/// and calls the broker's `/pairing/*` routes) implements it when the S3.2/S3.1
/// seams land.
abstract interface class DockingApi {
  /// Mint a fresh Docking Code, or throw [DockingError] with the `.env` fix.
  Future<DockingCode> mint({
    required DockingScope scope,
    required Duration validity,
  });

  /// Current enrolment keys + paired consoles.
  Future<DockingList> list();

  /// Revoke an unconsumed enrolment key.
  Future<void> revokeKey(String kid);

  /// Revoke a paired console (its dial-in is refused within seconds).
  Future<void> revokeConsole(String clientId);

  /// Renew a paired console's 90-day sliding expiry (never widens scope).
  Future<void> renewConsole(String clientId);

  /// Open the control window for [window] on a console.
  Future<void> setControlWindow(String clientId, Duration window);
}

/// In-memory [DockingApi] for tests and for the fake-broker bring-up. Deterministic
/// (no wall clock in the codes themselves beyond the supplied [now]); scripts a
/// mint failure via [failMintWith].
class FakeDockingApi implements DockingApi {
  final DateTime now;

  /// When set, [mint] throws this instead of succeeding.
  DockingError? failMintWith;

  final List<DockingKey> _keys = [];
  final List<DockingConsole> _consoles = [];
  int _seq = 0;

  FakeDockingApi({DateTime? now, List<DockingConsole> consoles = const []})
      : now = now ?? DateTime(2026, 1, 1) {
    _consoles.addAll(consoles);
  }

  @override
  Future<DockingCode> mint({
    required DockingScope scope,
    required Duration validity,
  }) async {
    if (failMintWith != null) throw failMintWith!;
    _seq++;
    final kid = 'kid-$_seq';
    _keys.add(DockingKey(
      kid: kid,
      label: 'code $_seq',
      scope: scope,
      unboundUntil: now.add(validity),
    ));
    return DockingCode(
      kid: kid,
      code: 'nk1-fake-${scope.name}-$_seq-abcd-efgh',
      fingerprintPhrase: 'amber dallas signal quiet harbor',
      scope: scope,
      unboundUntil: now.add(validity),
    );
  }

  @override
  Future<DockingList> list() async =>
      DockingList(keys: List.of(_keys), consoles: List.of(_consoles));

  @override
  Future<void> revokeKey(String kid) async =>
      _keys.removeWhere((k) => k.kid == kid);

  @override
  Future<void> revokeConsole(String clientId) async =>
      _consoles.removeWhere((c) => c.clientId == clientId);

  @override
  Future<void> renewConsole(String clientId) async {/* no-op for the fake */}

  @override
  Future<void> setControlWindow(String clientId, Duration window) async {
    final i = _consoles.indexWhere((c) => c.clientId == clientId);
    if (i < 0) return;
    final c = _consoles[i];
    _consoles[i] = DockingConsole(
      clientId: c.clientId,
      label: c.label,
      scope: c.scope,
      lastIp: c.lastIp,
      controlWindowUntil: now.add(window),
    );
  }
}
