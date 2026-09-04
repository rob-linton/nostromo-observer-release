// S3.5 (seam-independent) — BrokerDockingApi against a fake HTTP broker that
// speaks the §9.5 / H3 pairing contract. Proves the routes, the two caller
// classes (mint token for widen routes, broker bearer for list/revoke), the
// request bodies, response parsing, and the typed error mapping — WITHOUT w1's
// live broker or w2's codec.
import 'dart:convert';
import 'dart:io';

import 'package:flutter_test/flutter_test.dart';
import 'package:term/src/docking.dart';
import 'package:term/src/docking_broker.dart';

class _Req {
  final String method;
  final String path;
  final String? auth;
  final Map<String, dynamic> body;
  _Req(this.method, this.path, this.auth, this.body);
}

/// A scriptable fake broker: records each request and answers from [responder].
class _FakePairingBroker {
  final HttpServer _server;
  final List<_Req> requests = [];

  /// Returns `(status, jsonBody)` for a given request.
  (int, Object?) Function(_Req req) responder = (_) => (200, const {});

  _FakePairingBroker._(this._server);

  String get baseUrl => 'http://127.0.0.1:${_server.port}';

  static Future<_FakePairingBroker> start() async {
    final s = await HttpServer.bind(InternetAddress.loopbackIPv4, 0);
    final b = _FakePairingBroker._(s);
    s.listen((req) async {
      final raw = await utf8.decoder.bind(req).join();
      final body = raw.isEmpty ? <String, dynamic>{} : jsonDecode(raw) as Map<String, dynamic>;
      final r = _Req(req.method, req.uri.path,
          req.headers.value('authorization'), body);
      b.requests.add(r);
      final (status, json) = b.responder(r);
      req.response
        ..statusCode = status
        ..headers.contentType = ContentType.json
        ..write(json == null ? '' : jsonEncode(json));
      await req.response.close();
    });
    return b;
  }

  Future<void> stop() => _server.close(force: true);
}

void main() {
  late _FakePairingBroker broker;
  late BrokerDockingApi api;

  setUp(() async {
    broker = await _FakePairingBroker.start();
    api = BrokerDockingApi(
      baseUrl: broker.baseUrl,
      mintToken: 'MINT-TOK',
      bearerToken: 'BEARER-TOK',
    );
  });
  tearDown(() => broker.stop());

  test('mint POSTs /pairing/keys with the MINT token + {scope, validity_secs}',
      () async {
    broker.responder = (r) => (200, {
          'kid': 'k1',
          'code': 'nk1-ys9qqq-qvytvk-4tmcax',
          'fingerprint_phrase': 'amber dallas signal quiet harbor',
          'scope': 'control',
          'unbound_until': '2026-01-01T00:10:00+00:00',
        });

    final code = await api.mint(
        scope: DockingScope.control, validity: const Duration(minutes: 10));

    final req = broker.requests.single;
    expect(req.method, 'POST');
    expect(req.path, '/pairing/keys');
    expect(req.auth, 'Bearer MINT-TOK'); // widen route uses the mint token
    expect(req.body['scope'], 'control');
    expect(req.body['validity_secs'], 600);

    expect(code.kid, 'k1');
    expect(code.code, 'nk1-ys9qqq-qvytvk-4tmcax');
    expect(code.fingerprintPhrase, 'amber dallas signal quiet harbor');
    expect(code.scope, DockingScope.control);
  });

  test('a refused mint surfaces the broker\'s verbatim env_fix', () async {
    broker.responder = (_) => (409, {
          'error': 'bridge on loopback',
          'env_fix': 'BRIDGE_BIND=192.0.2.101:8922\nBRIDGE_PASS=…',
        });

    await expectLater(
      api.mint(scope: DockingScope.view, validity: const Duration(minutes: 10)),
      throwsA(isA<DockingError>()
          .having((e) => e.envFix, 'envFix', contains('BRIDGE_BIND=192.0.2.101:8922'))
          .having((e) => e.code, 'code', DockingErrorCode.mintRefused)),
    );
  });

  test('a 429 mint maps to rateLimited', () async {
    broker.responder = (_) => (429, {'error': 'slow down'});
    await expectLater(
      api.mint(scope: DockingScope.view, validity: const Duration(minutes: 1)),
      throwsA(isA<DockingError>()
          .having((e) => e.code, 'code', DockingErrorCode.rateLimited)),
    );
  });

  test('list GETs /pairing with the BEARER and maps codes/clients', () async {
    broker.responder = (_) => (200, {
          'codes': [
            {'kid': 'k1', 'label': 'c1', 'scope': 'control', 'unbound_until': '2026-01-01T00:10:00+00:00', 'bound_client': null},
            {'kid': 'k2', 'label': 'used', 'scope': 'view', 'unbound_until': '2026-01-01T00:10:00+00:00', 'bound_client': 'cid-9'},
          ],
          'clients': [
            {'client_id': 'cid-1', 'label': 'laptop', 'scope': 'control', 'last_ip': '192.0.2.105', 'revoked': false, 'control_window_until': null},
            {'client_id': 'cid-2', 'label': 'gone', 'scope': 'view', 'last_ip': '192.0.2.15', 'revoked': true},
          ],
        });

    final l = await api.list();
    final req = broker.requests.single;
    expect(req.method, 'GET');
    expect(req.path, '/pairing');
    expect(req.auth, 'Bearer BEARER-TOK'); // deny route uses the bearer

    // Only the UNBOUND code is an enrolment key.
    expect(l.keys.map((k) => k.kid), ['k1']);
    // The revoked console is dropped.
    expect(l.consoles.map((c) => c.clientId), ['cid-1']);
    expect(l.consoles.single.lastIp, '192.0.2.105');
    expect(l.consoles.single.scope, DockingScope.control);
  });

  test('revokeKey DELETEs /pairing/keys/:kid with the bearer', () async {
    broker.responder = (_) => (200, const {});
    await api.revokeKey('k1');
    final req = broker.requests.single;
    expect(req.method, 'DELETE');
    expect(req.path, '/pairing/keys/k1');
    expect(req.auth, 'Bearer BEARER-TOK');
  });

  test('revokeConsole DELETEs /pairing/clients/:id with the bearer', () async {
    broker.responder = (_) => (200, const {});
    await api.revokeConsole('cid-1');
    final req = broker.requests.single;
    expect(req.method, 'DELETE');
    expect(req.path, '/pairing/clients/cid-1');
    expect(req.auth, 'Bearer BEARER-TOK');
  });

  test('renewConsole POSTs /renew with the MINT token and no scope', () async {
    broker.responder = (_) => (200, const {});
    await api.renewConsole('cid-1');
    final req = broker.requests.single;
    expect(req.method, 'POST');
    expect(req.path, '/pairing/clients/cid-1/renew');
    expect(req.auth, 'Bearer MINT-TOK');
    expect(req.body.containsKey('scope'), isFalse); // never accepts a scope
  });

  test('setControlWindow POSTs the ship-wide /pairing/control-window {hours}',
      () async {
    broker.responder = (_) => (200, const {});
    await api.setControlWindow('cid-1', const Duration(hours: 2));
    final req = broker.requests.single;
    expect(req.method, 'POST');
    expect(req.path, '/pairing/control-window'); // ship-wide, no client id
    expect(req.auth, 'Bearer MINT-TOK');
    expect(req.body['hours'], 2);
  });

  test('the injected StubDockingCodec throws only when the broker omits `code`',
      () async {
    // Broker returns raw parts and no encoded code → the codec seam is used.
    broker.responder = (_) => (200, {
          'kid': 'k1',
          'parts': {
            'ipv6': false,
            'addr': '10.0.0.12',
            'port': 8921,
            'pin': [1, 2, 3],
            'cred': [4, 5, 6],
            'scope': 'control',
          },
        });
    await expectLater(
      api.mint(scope: DockingScope.control, validity: const Duration(minutes: 10)),
      throwsA(isA<DockingCodecError>()),
    );
  });
}
