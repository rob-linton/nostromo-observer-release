// S3.5 — BrokerDockingApi against a fake broker that mirrors the LANDED S3.2b
// contract (broker/src/routes.rs `pairing_*` @ 33420ba): 200 + `{ok: bool}`
// envelopes, the `fix` env-key, epoch-ms timestamps, and per-client
// control-window. Proves routes, the two caller classes (mint token vs broker
// bearer), request bodies, response parsing, and typed error mapping — without
// w1's live broker.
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

class _FakePairingBroker {
  final HttpServer _server;
  final List<_Req> requests = [];
  (int, Object?) Function(_Req req) responder = (_) => (200, {'ok': true});

  _FakePairingBroker._(this._server);
  String get baseUrl => 'http://127.0.0.1:${_server.port}';

  static Future<_FakePairingBroker> start() async {
    final s = await HttpServer.bind(InternetAddress.loopbackIPv4, 0);
    final b = _FakePairingBroker._(s);
    s.listen((req) async {
      final raw = await utf8.decoder.bind(req).join();
      final body = raw.isEmpty ? <String, dynamic>{} : jsonDecode(raw) as Map<String, dynamic>;
      final r = _Req(req.method, req.uri.path, req.headers.value('authorization'), body);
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
    broker.responder = (_) => (200, {
          'ok': true,
          'kid': 'k1',
          'code': 'nk1-ys9qqq-qvytvk-4tmcax',
          'fingerprint_phrase': 'amber dallas signal quiet harbor',
          'scope': 'control',
        });

    final code = await api.mint(
        scope: DockingScope.control, validity: const Duration(minutes: 10));

    final req = broker.requests.single;
    expect(req.method, 'POST');
    expect(req.path, '/pairing/keys');
    expect(req.auth, 'Bearer MINT-TOK');
    expect(req.body['scope'], 'control');
    expect(req.body['validity_secs'], 600);

    expect(code.kid, 'k1');
    expect(code.code, 'nk1-ys9qqq-qvytvk-4tmcax');
    expect(code.fingerprintPhrase, 'amber dallas signal quiet harbor');
    expect(code.scope, DockingScope.control);
  });

  test('a refused mint is 200 + {ok:false, error, fix} and surfaces the fix',
      () async {
    broker.responder = (_) => (200, {
          'ok': false,
          'error': 'NOSTROMO_VPN_ADDR unset or loopback',
          'fix': 'set BRIDGE_BIND=<wg-ip>:892N and BRIDGE_PASS in .env, then restart the bridge',
        });

    await expectLater(
      api.mint(scope: DockingScope.view, validity: const Duration(minutes: 10)),
      throwsA(isA<DockingError>()
          .having((e) => e.envFix, 'envFix', contains('BRIDGE_BIND=<wg-ip>:892N'))
          .having((e) => e.code, 'code', DockingErrorCode.mintRefused)),
    );
  });

  test('a 401 (auth) on a widen route throws', () async {
    broker.responder = (_) => (401, {'error': 'unauthorized'});
    await expectLater(
      api.mint(scope: DockingScope.view, validity: const Duration(minutes: 1)),
      throwsA(isA<DockingError>()),
    );
  });

  test('list GETs /pairing with the BEARER; epoch-ms times; filters bound/revoked',
      () async {
    // 2026-01-01T00:10:00Z in ms.
    const unbound = 1767225000000;
    const win = 1767225600000;
    broker.responder = (_) => (200, {
          'ok': true,
          'codes': [
            {'kid': 'k1', 'label': 'c1', 'scope': 'control', 'unbound_until': unbound, 'bound_client': null},
            {'kid': 'k2', 'label': 'used', 'scope': 'view', 'unbound_until': unbound, 'bound_client': 'cid-9'},
          ],
          'clients': [
            {'client_id': 'cid-1', 'label': 'laptop', 'scope': 'control', 'last_ip': '192.0.2.105', 'revoked': false, 'control_window_until': win},
            {'client_id': 'cid-2', 'label': 'gone', 'scope': 'view', 'last_ip': '192.0.2.15', 'revoked': true, 'control_window_until': 0},
          ],
        });

    final l = await api.list();
    final req = broker.requests.single;
    expect(req.method, 'GET');
    expect(req.path, '/pairing');
    expect(req.auth, 'Bearer BEARER-TOK');

    // Only the unbound code is an enrolment key.
    expect(l.keys.map((k) => k.kid), ['k1']);
    expect(l.keys.single.unboundUntil.millisecondsSinceEpoch, unbound);
    // The revoked console is dropped.
    expect(l.consoles.map((c) => c.clientId), ['cid-1']);
    expect(l.consoles.single.lastIp, '192.0.2.105');
    expect(l.consoles.single.scope, DockingScope.control);
    expect(l.consoles.single.controlWindowUntil!.millisecondsSinceEpoch, win);
  });

  test('an xo-scoped record is shown as CONTROL', () async {
    broker.responder = (_) => (200, {
          'ok': true,
          'codes': const [],
          'clients': [
            {'client_id': 'x', 'label': 'a', 'scope': 'xo', 'last_ip': '192.0.2.228', 'revoked': false, 'control_window_until': 0},
          ],
        });
    final l = await api.list();
    expect(l.consoles.single.scope, DockingScope.control);
  });

  test('revokeKey DELETEs /pairing/keys/:kid with the bearer (ok:false tolerated)',
      () async {
    broker.responder = (_) => (200, {'ok': false, 'kid': 'k1'}); // already gone
    await api.revokeKey('k1'); // must not throw
    final req = broker.requests.single;
    expect(req.method, 'DELETE');
    expect(req.path, '/pairing/keys/k1');
    expect(req.auth, 'Bearer BEARER-TOK');
  });

  test('revokeConsole DELETEs /pairing/clients/:id with the bearer', () async {
    broker.responder = (_) => (200, {'ok': true});
    await api.revokeConsole('cid-1');
    final req = broker.requests.single;
    expect(req.method, 'DELETE');
    expect(req.path, '/pairing/clients/cid-1');
    expect(req.auth, 'Bearer BEARER-TOK');
  });

  test('renewConsole POSTs /renew with the MINT token and no scope; ok:false throws',
      () async {
    broker.responder = (_) => (200, {'ok': false, 'error': 'unknown-client'});
    await expectLater(api.renewConsole('cid-1'), throwsA(isA<DockingError>()));
    final req = broker.requests.single;
    expect(req.method, 'POST');
    expect(req.path, '/pairing/clients/cid-1/renew');
    expect(req.auth, 'Bearer MINT-TOK');
    expect(req.body.containsKey('scope'), isFalse);
  });

  test('setControlWindow POSTs /pairing/control-window {client_id, hours} (mint token)',
      () async {
    broker.responder = (_) => (200, {'ok': true, 'control_window_until': 123});
    await api.setControlWindow('cid-1', const Duration(hours: 2));
    final req = broker.requests.single;
    expect(req.method, 'POST');
    expect(req.path, '/pairing/control-window');
    expect(req.auth, 'Bearer MINT-TOK');
    expect(req.body['client_id'], 'cid-1'); // per-client, in the body
    expect(req.body['hours'], 2);
  });

  test('error strings map to typed codes (cred-bound-elsewhere)', () async {
    broker.responder = (_) => (200, {'ok': false, 'error': 'cred-bound-elsewhere'});
    await expectLater(
      api.list(),
      throwsA(isA<DockingError>()
          .having((e) => e.code, 'code', DockingErrorCode.credBoundElsewhere)),
    );
  });

  test('the codec seam fires only when the broker omits `code`', () async {
    broker.responder = (_) => (200, {
          'ok': true,
          'kid': 'k1',
          'parts': {'ipv6': false, 'addr': '10.0.0.12', 'port': 8921, 'pin': [1], 'cred': [2], 'scope': 'control'},
        });
    await expectLater(
      api.mint(scope: DockingScope.control, validity: const Duration(minutes: 10)),
      throwsA(isA<DockingCodecError>()),
    );
  });
}
