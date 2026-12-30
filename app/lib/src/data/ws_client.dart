import 'dart:async';
import 'dart:convert';
import 'dart:math';

import 'package:flutter/foundation.dart';
import 'package:web_socket_channel/web_socket_channel.dart';

import 'api_client.dart';
import 'models/ws_message.dart';

enum WsConnectionStatus { connecting, connected, disconnected }

/// WebSocket stream + reconnect manager.
///
/// Exposes a broadcast `Stream<WsMessage>`. On disconnect, reconnects with
/// exponential backoff + jitter (1 s → 30 s cap). On `AppLifecycleState.resumed`
/// the caller should invoke [forceReconnect].
///
/// Tracks `highWaterId` from each snapshot and discards `WsEvent` messages
/// with `event.id <= highWaterId` (belt-and-braces guard against reconnect race).
/// On `WsResync`, refetches missed events via `ApiClient.getEvents` and pushes
/// them into the same stream.
class WsClient {
  final String? url;
  final ApiClient? api;

  final _controller = StreamController<WsMessage>.broadcast();
  final _statusController = StreamController<WsConnectionStatus>.broadcast();
  WebSocketChannel? _channel;
  StreamSubscription? _sub;
  Timer? _reconnectTimer;
  int _retry = 0;
  int _highWaterId = 0;
  bool _disposed = false;

  // Last-seen event id PER session, used for resync back-fetch.
  final Map<String, int> _lastSeenBySession = {};

  WsClient({
    required ApiClient this.api,
    required String this.url,
  }) {
    _connect();
  }

  /// Offline previews stay offline even if the app resumes or reconnects.
  WsClient.offline() : url = null, api = null;

  Stream<WsMessage> get stream => _controller.stream;
  Stream<WsConnectionStatus> get status => _statusController.stream;

  void _connect() {
    if (_disposed || url == null) return;
    _statusController.add(WsConnectionStatus.connecting);
    try {
      final ch = WebSocketChannel.connect(Uri.parse(url!));
      _channel = ch;
      _sub = ch.stream.listen(
        _onData,
        onError: (Object err, StackTrace st) {
          debugPrint('ws error: $err');
          _scheduleReconnect();
        },
        onDone: () {
          debugPrint('ws closed');
          _scheduleReconnect();
        },
        cancelOnError: true,
      );
    } catch (e) {
      debugPrint('ws connect exception: $e');
      _scheduleReconnect();
    }
  }

  void _onData(dynamic raw) {
    String text;
    if (raw is String) {
      text = raw;
    } else if (raw is List<int>) {
      text = utf8.decode(raw);
    } else {
      return;
    }

    final Map<String, dynamic> j;
    try {
      j = jsonDecode(text) as Map<String, dynamic>;
    } catch (_) {
      return;
    }

    final msg = WsMessage.fromJson(j);
    if (msg == null) return;

    // If we got here, the socket is healthy.
    if (_retry != 0) {
      _retry = 0;
    }
    _statusController.add(WsConnectionStatus.connected);

    switch (msg) {
      case WsSnapshot s:
        _highWaterId = s.highWaterId;
        _lastSeenBySession.clear();
        for (final ses in s.sessions) {
          _lastSeenBySession[ses.sessionId] = ses.lastEventId;
        }
      case WsEvent e:
        if (e.event.id <= _highWaterId) {
          return; // discard — already covered by snapshot
        }
        final prev = _lastSeenBySession[e.sessionId] ?? 0;
        if (e.event.id > prev) {
          _lastSeenBySession[e.sessionId] = e.event.id;
        }
      case WsPing _:
        _sendPong();
        return; // don't leak pings to listeners
      case WsResync _:
        _handleResync();
        return;
      default:
        break;
    }

    _controller.add(msg);
  }

  void _sendPong() {
    _channel?.sink.add(jsonEncode({'type': 'pong'}));
  }

  /// Fetch any events we missed for each known session since our last-seen id,
  /// and emit them as synthetic `WsEvent`s so downstream state stays correct.
  Future<void> _handleResync() async {
    debugPrint('ws: resync requested, back-fetching');
    final entries = _lastSeenBySession.entries.toList();
    for (final e in entries) {
      try {
        final evs = await api!.getEvents(e.key, sinceId: e.value, limit: 500);
        for (final ev in evs.reversed) {
          if (ev.id <= e.value) continue;
          _lastSeenBySession[ev.sessionId] = ev.id;
          _controller.add(WsEvent(sessionId: ev.sessionId, event: ev));
        }
      } catch (err) {
        debugPrint('resync fetch for ${e.key} failed: $err');
      }
    }
  }

  void _scheduleReconnect() {
    if (_disposed) return;
    _statusController.add(WsConnectionStatus.disconnected);
    _teardown();
    final base = min(30, 1 << _retry.clamp(0, 5)).toDouble();
    final jitter = Random().nextDouble();
    final delay = Duration(milliseconds: ((base + jitter) * 1000).toInt());
    _retry = (_retry + 1).clamp(0, 5);
    _reconnectTimer?.cancel();
    _reconnectTimer = Timer(delay, _connect);
  }

  void _teardown() {
    _sub?.cancel();
    _sub = null;
    try {
      _channel?.sink.close();
    } catch (_) {}
    _channel = null;
  }

  /// Abandon the current socket and reconnect now. Call when the OS tells us
  /// the app/laptop has woken from sleep — the socket may look alive but isn't.
  void forceReconnect() {
    if (_disposed) return;
    _retry = 0;
    _reconnectTimer?.cancel();
    _teardown();
    _connect();
  }

  void dispose() {
    _disposed = true;
    _reconnectTimer?.cancel();
    _teardown();
    _controller.close();
    _statusController.close();
  }
}
