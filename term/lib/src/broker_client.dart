/// Talks to the broker. Registers the pane (or reconnects with a saved
/// reconnect_token), opens the WS, ships output/screen/ready/user_input_marker
/// messages, receives input/control/paused/notify/resize, and reconnects on
/// drop with exponential backoff.
library;

import 'dart:async';
import 'dart:convert';
import 'dart:typed_data';

import 'package:http/http.dart' as http;
import 'package:web_socket_channel/io.dart';
import 'package:web_socket_channel/web_socket_channel.dart';

enum BrokerConnectionState { offline, connected, reconnected }

enum Role { worker, controller }

/// Inbound messages from broker to term.
sealed class BrokerInbound {}

class InputCmd extends BrokerInbound {
  final String text;
  final bool pressEnter;
  InputCmd(this.text, this.pressEnter);
}

class ControlCmd extends BrokerInbound {
  final String key;
  ControlCmd(this.key);
}

class PausedCmd extends BrokerInbound {
  final bool paused;
  PausedCmd(this.paused);
}

class NotifyCmd extends BrokerInbound {
  final String text;
  NotifyCmd(this.text);
}

class ResizeCmd extends BrokerInbound {
  final int cols;
  final int rows;
  ResizeCmd(this.cols, this.rows);
}

class BrokerClient {
  final String baseUrl;
  final String token;
  final String label;
  final String cwd;
  final Role role;
  int cols;
  int rows;

  String? _paneId;
  String? _reconnectToken;
  WebSocketChannel? _channel;
  StreamSubscription? _wsSub;
  Timer? _reconnectTimer;
  int _reconnectAttempt = 0;
  bool _stopped = false;
  DateTime? _lastUserInputAt;
  BrokerConnectionState _currentState = BrokerConnectionState.offline;

  final _state = StreamController<BrokerConnectionState>.broadcast();
  final _inbound = StreamController<BrokerInbound>.broadcast();

  BrokerConnectionState get currentState => _currentState;

  BrokerClient({
    required this.baseUrl,
    required this.token,
    required this.label,
    required this.cwd,
    required this.role,
    required this.cols,
    required this.rows,
  });

  String? get paneId => _paneId;
  String? get reconnectToken => _reconnectToken;
  Stream<BrokerConnectionState> get state => _state.stream;
  Stream<BrokerInbound> get inbound => _inbound.stream;

  Future<bool> register() async {
    try {
      final res = await http.post(
        Uri.parse('$baseUrl/panes/register'),
        headers: _jsonHeaders(),
        body: jsonEncode({
          'label': label,
          'cwd': cwd,
          'cols': cols,
          'rows': rows,
          'role': role == Role.worker ? 'worker' : 'controller',
        }),
      );
      if (res.statusCode != 200) {
        _logHttp('register', res);
        return false;
      }
      final body = jsonDecode(res.body) as Map<String, dynamic>;
      _paneId = body['pane_id'] as String;
      _reconnectToken = body['reconnect_token'] as String;
      _connectWebSocket(isResume: false);
      return true;
    } catch (e) {
      // ignore: avoid_print
      print('[broker] register error: $e');
      return false;
    }
  }

  /// Schedule a reconnect; called on WS drop or transient errors.
  void _scheduleReconnect() {
    if (_stopped) return;
    _reconnectAttempt = (_reconnectAttempt + 1).clamp(0, 10);
    final delaySec =
        (1 << (_reconnectAttempt - 1).clamp(0, 5)).clamp(1, 30); // 1,2,4,8,16,30
    _reconnectTimer?.cancel();
    _currentState = BrokerConnectionState.offline;
    _state.add(_currentState);
    _reconnectTimer = Timer(Duration(seconds: delaySec), _attemptReconnect);
  }

  Future<void> _attemptReconnect() async {
    if (_stopped) return;
    if (_reconnectToken == null) return;
    try {
      final res = await http.post(
        Uri.parse('$baseUrl/panes/reconnect'),
        headers: _jsonHeaders(),
        body: jsonEncode({'reconnect_token': _reconnectToken}),
      );
      if (res.statusCode == 200) {
        final body = jsonDecode(res.body) as Map<String, dynamic>;
        _paneId = body['pane_id'] as String;
        _connectWebSocket(isResume: true);
      } else if (res.statusCode == 404) {
        // Token expired; register fresh.
        await register();
      } else {
        _scheduleReconnect();
      }
    } catch (_) {
      _scheduleReconnect();
    }
  }

  void _connectWebSocket({required bool isResume}) {
    if (_paneId == null) return;
    final wsUri = Uri.parse('$baseUrl/panes/$_paneId/ws'.replaceFirst('http', 'ws'));
    try {
      _channel = IOWebSocketChannel.connect(
        wsUri,
        headers: {
          'Authorization': 'Bearer $token',
          'Host': '127.0.0.1',
        },
      );
      _reconnectAttempt = 0;
      _currentState = isResume
          ? BrokerConnectionState.reconnected
          : BrokerConnectionState.connected;
      _state.add(_currentState);
      _wsSub = _channel!.stream.listen(
        _onWsMessage,
        onError: (e) => _onWsError(e),
        onDone: _onWsDone,
        cancelOnError: false,
      );
    } catch (e) {
      // ignore: avoid_print
      print('[broker] ws connect error: $e');
      _scheduleReconnect();
    }
  }

  void _onWsMessage(dynamic data) {
    try {
      final s = data is String
          ? data
          : (data is List<int> ? utf8.decode(data) : data.toString());
      final msg = jsonDecode(s) as Map<String, dynamic>;
      switch (msg['type'] as String?) {
        case 'input':
          _inbound.add(InputCmd(
            (msg['text'] as String?) ?? '',
            (msg['press_enter'] as bool?) ?? true,
          ));
          break;
        case 'control':
          _inbound.add(ControlCmd((msg['key'] as String?) ?? ''));
          break;
        case 'paused':
          _inbound.add(PausedCmd((msg['paused'] as bool?) ?? false));
          break;
        case 'notify':
          _inbound.add(NotifyCmd((msg['text'] as String?) ?? ''));
          break;
        case 'resize':
          _inbound.add(ResizeCmd(
            (msg['cols'] as num?)?.toInt() ?? cols,
            (msg['rows'] as num?)?.toInt() ?? rows,
          ));
          break;
      }
    } catch (e) {
      // ignore: avoid_print
      print('[broker] ws decode error: $e raw=$data');
    }
  }

  void _onWsError(Object e) {
    // ignore: avoid_print
    print('[broker] ws error: $e');
  }

  void _onWsDone() {
    _wsSub?.cancel();
    _wsSub = null;
    _channel = null;
    if (!_stopped) _scheduleReconnect();
  }

  // ----- Outbound ---------------------------------------------------------

  void shipOutput(Uint8List bytes) {
    final ch = _channel;
    if (ch == null) return;
    try {
      ch.sink.add(jsonEncode({
        'type': 'output',
        'bytes_b64': base64.encode(bytes),
      }));
    } catch (_) {/* WS drop; reconnect path will fire */}
  }

  void shipScreen(String text, int cols, int rows) {
    final ch = _channel;
    if (ch == null) return;
    try {
      ch.sink.add(jsonEncode({
        'type': 'screen',
        'cols': cols,
        'rows': rows,
        'text': text,
      }));
    } catch (_) {}
  }

  void markReady() {
    final ch = _channel;
    if (ch == null) return;
    try {
      ch.sink.add(jsonEncode({'type': 'ready'}));
    } catch (_) {}
  }

  /// Debounced on the caller side; we still rate-limit here to avoid
  /// flooding if the caller misbehaves.
  void shipUserInputMarker() {
    final now = DateTime.now();
    if (_lastUserInputAt != null &&
        now.difference(_lastUserInputAt!) < const Duration(milliseconds: 100)) {
      return;
    }
    _lastUserInputAt = now;
    final ch = _channel;
    if (ch == null) return;
    try {
      ch.sink.add(jsonEncode({'type': 'user_input_marker'}));
    } catch (_) {}
  }

  /// Pushes a paused toggle to the broker. Broker stores authoritative state
  /// and echoes back via a Paused inbound — UI listens to that to update.
  void setPausedLocal(bool paused) {
    final ch = _channel;
    if (ch == null) return;
    try {
      ch.sink.add(jsonEncode({'type': 'paused', 'paused': paused}));
    } catch (_) {}
  }

  void shipResize(int cols, int rows) {
    this.cols = cols;
    this.rows = rows;
    final ch = _channel;
    if (ch == null) return;
    try {
      ch.sink.add(jsonEncode({'type': 'resize', 'cols': cols, 'rows': rows}));
    } catch (_) {}
  }

  Future<void> close() async {
    _stopped = true;
    _reconnectTimer?.cancel();
    await _wsSub?.cancel();
    await _channel?.sink.close();
    await _state.close();
    await _inbound.close();
  }

  Map<String, String> _jsonHeaders() => {
        'Authorization': 'Bearer $token',
        'Content-Type': 'application/json',
        'Host': '127.0.0.1',
      };

  void _logHttp(String op, http.Response res) {
    // ignore: avoid_print
    print('[broker] $op HTTP ${res.statusCode}: ${res.body}');
  }
}
