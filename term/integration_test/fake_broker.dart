// An in-process fake NOSTROMO broker for term integration tests (S3.6).
//
// It binds an ephemeral loopback port and speaks just enough of the broker's
// HTTP + WS surface for a real [BrokerClient] to register and open its socket:
//   POST /panes/register           -> { pane_id, reconnect_token }
//   GET  /panes/:id/ws  (upgrade)  -> an open WebSocket kept alive
// Every register body is captured in [registerBodies] so a test can assert what
// actually went onto the wire (e.g. the frozen `role` value). No auth is
// enforced — these tests exercise the term side, not the broker's guards.
//
// Usage:
//   final broker = await FakeBroker.start();
//   addTearDown(broker.stop);
//   final client = BrokerClient(baseUrl: broker.baseUrl, ...);
//   ...
//   broker.stop();
import 'dart:async';
import 'dart:convert';
import 'dart:io';

class FakeBroker {
  FakeBroker._(this._server);

  final HttpServer _server;
  final List<Map<String, dynamic>> registerBodies = [];
  final List<WebSocket> _sockets = [];
  int _paneSeq = 0;

  /// Optional hook: return a custom JSON map for a register response, given the
  /// captured body. Defaults to a fresh pane id + reconnect token.
  Map<String, dynamic> Function(Map<String, dynamic> body)? onRegister;

  String get baseUrl => 'http://127.0.0.1:${_server.port}';

  static Future<FakeBroker> start() async {
    final server = await HttpServer.bind(InternetAddress.loopbackIPv4, 0);
    final broker = FakeBroker._(server);
    broker._serve();
    return broker;
  }

  void _serve() {
    _server.listen((HttpRequest req) async {
      final path = req.uri.path;
      if (req.method == 'POST' && path == '/panes/register') {
        final raw = await utf8.decoder.bind(req).join();
        final body = (raw.isEmpty ? {} : jsonDecode(raw)) as Map<String, dynamic>;
        registerBodies.add(body);
        final resp = onRegister?.call(body) ??
            {
              'pane_id': 'pane-${++_paneSeq}',
              'reconnect_token': 'rtok-$_paneSeq',
            };
        req.response
          ..statusCode = 200
          ..headers.contentType = ContentType.json
          ..write(jsonEncode(resp));
        await req.response.close();
        return;
      }
      if (path.startsWith('/panes/') && path.endsWith('/ws')) {
        if (WebSocketTransformer.isUpgradeRequest(req)) {
          final ws = await WebSocketTransformer.upgrade(req);
          _sockets.add(ws);
          // Drain inbound (heartbeats/output) so the socket stays open; the
          // term treats an open socket as `connected`.
          ws.listen((_) {}, onDone: () => _sockets.remove(ws), cancelOnError: false);
          return;
        }
      }
      req.response.statusCode = 404;
      await req.response.close();
    });
  }

  Future<void> stop() async {
    for (final ws in List<WebSocket>.from(_sockets)) {
      await ws.close();
    }
    _sockets.clear();
    await _server.close(force: true);
  }
}
