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

/// FROZEN wire value for a role (§9.3 chain-of-command). Every hop keys on the
/// byte strings `controller`/`worker` — serde, `?role=`, `role_filter`,
/// `allow_controller`, `OBSERVER_TERM_SPAWN_ROLE`, `layouts.json`, audit/bus
/// JSONL, the register body. NEVER change these strings; `role_wire_test.dart`
/// is the tripwire that pins them.
String roleWire(Role role) => role == Role.worker ? 'worker' : 'controller';

/// Parse a frozen wire value back into a [Role] (the inverse of [roleWire]).
/// Anything that is not the exact byte string `controller` — including the
/// DISPLAY words `XO` / `CREW` — is a worker, matching every read site's
/// historical default. Like [roleWire], this is the ONLY place the term turns a
/// wire string back into a role: the spawn env (`OBSERVER_TERM_SPAWN_ROLE`), the
/// roster frames and the dock-icon arg all go through this pair, so
/// `role_wire_test.dart` pins them all at once.
Role roleFromWire(String? wire) =>
    wire == 'controller' ? Role.controller : Role.worker;

/// DISPLAY-ONLY name for a role (S1.1, §9.3): the per-harness AI controller is
/// the **XO** (Executive Officer), the workers are the **Crew**. This is a pure
/// UX rename — the wire value stays `controller`/`worker` (see [roleWire]).
String roleDisplay(Role role) => role == Role.worker ? 'CREW' : 'XO';

/// The exact JSON body posted to `POST /panes/register`. Extracted so the
/// frozen wire `role` value can be pinned by a test without a live broker
/// (S0.5 Dart half); [register] serialises this verbatim.
Map<String, dynamic> registerBody({
  required String label,
  required String cwd,
  required int cols,
  required int rows,
  required Role role,
  required bool headless,
}) =>
    {
      'label': label,
      'cwd': cwd,
      'cols': cols,
      'rows': rows,
      'role': roleWire(role),
      'headless': headless,
    };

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

/// Broker → headless term: write [line] (a stream-json `control_request`
/// interrupt) to the worker's stdin. Never a signal (see HeadlessWorker).
class HeadlessInterruptCmd extends BrokerInbound {
  final String requestId;
  final String line;
  HeadlessInterruptCmd(this.requestId, this.line);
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

/// B3: the broker asks THIS term (the resident launcher — the controller) to
/// fork a new detached worker window seeded to boot straight into `cwd`.
/// `hidden` (B5) starts the new worker with its window ordered out.
class SpawnWorkerCmd extends BrokerInbound {
  final String role; // "worker" | "controller"
  final String cwd;
  final String label;
  final bool hidden;

  /// Phase C: the controller's model DISPLAY (e.g. "Opus 4.8") to seed the new
  /// worker with — inherited at spawn. Empty = account default. The receiving
  /// term resolves the display to a `/model` arg (`resolveModelArg`).
  final String model;

  /// The controller's current EFFORT level (e.g. "xhigh") to launch the new
  /// worker at. Empty = unknown / not relayable → the worker's own default.
  final String effort;
  SpawnWorkerCmd(this.role, this.cwd, this.label, this.hidden, this.model,
      [this.effort = '']);
}

/// Phase C: change THIS worker's model live to follow the controller's model.
/// `model` is the controller's display (e.g. "Opus 4.8"); the term resolves and
/// applies it (headless: a `/model` turn; pty: a `/model` inject).
class SetModelCmd extends BrokerInbound {
  final String model;
  SetModelCmd(this.model);
}

/// Change THIS worker's reasoning effort live to follow the controller's
/// (operator 2026-09-24). `effort` is a standard `--effort` level; the term
/// applies it with a free `/effort <level>` (headless: a stdin turn; pty: an
/// inject). Ultracode is never sent (the broker doesn't relay it).
class SetEffortCmd extends BrokerInbound {
  final String effort;
  SetEffortCmd(this.effort);
}

/// B3: the broker asks THIS pane's term to shut itself down (pty + window).
class KillCmd extends BrokerInbound {}

/// B5: the broker asks THIS pane's term to hide/show its OS window (pty stays
/// alive). Display-only — never injected into the pty.
class SetVisibleCmd extends BrokerInbound {
  final bool visible;
  SetVisibleCmd(this.visible);
}

/// A broker-native bus coordination event. The term injects it into the pty as
/// a `[bus]`-prefixed line and replies with a bus_ack so the broker marks it
/// delivered (and stops re-queuing it on reconnect).
class BusEventCmd extends BrokerInbound {
  final int id;
  final String from;
  final String kind;
  final String payload;
  BusEventCmd(this.id, this.from, this.kind, this.payload);
}

/// A published event, as projected into the fleet-wide GlobalBusFeed. Keyed for
/// the sidebar log by its TARGET (`delivered` ∪ `queued`) — `from` is ~always
/// the controller.
class BusEventSummary {
  final int id;
  final String from;
  final String kind;
  final String payload;
  final int tsMs;
  final List<String> delivered;
  final List<String> queued;
  BusEventSummary(this.id, this.from, this.kind, this.payload, this.tsMs,
      this.delivered, this.queued);

  static BusEventSummary fromJson(Map<String, dynamic> j) => BusEventSummary(
        (j['id'] as num?)?.toInt() ?? 0,
        (j['from'] as String?) ?? '',
        (j['kind'] as String?) ?? '',
        (j['payload'] as String?) ?? '',
        (j['ts_ms'] as num?)?.toInt() ?? 0,
        ((j['delivered'] as List?) ?? const []).map((e) => e.toString()).toList(),
        ((j['queued'] as List?) ?? const []).map((e) => e.toString()).toList(),
      );
}

/// One pane's state in the GlobalBusFeed roster.
class PaneRosterEntry {
  final String paneId;
  final String label;
  final String role;
  final bool ready;
  final bool paused;
  final bool userActive;
  final bool connected;
  final int lastBusAckId;
  final int busQueueLen;
  final int idleForSecs;
  final String topic;
  final bool visible;

  /// The pane's turn-state for the ROSTER idle-vs-working indicator:
  /// `"starting" | "working" | "idle" | "error"` for a headless worker, or
  /// `"ready"` for a pty / controller pane. Rendered as WORK / IDLE / ERR / RDY.
  /// Trailing-optional (default `"ready"`) so an older broker that omits the
  /// field — and existing positional call sites — degrade to RDY.
  final String state;
  PaneRosterEntry(this.paneId, this.label, this.role, this.ready, this.paused,
      this.userActive, this.connected, this.lastBusAckId, this.busQueueLen,
      this.idleForSecs, this.topic, this.visible,
      [this.state = 'ready']);

  static PaneRosterEntry fromJson(Map<String, dynamic> j) => PaneRosterEntry(
        (j['pane_id'] as String?) ?? '',
        (j['label'] as String?) ?? '',
        (j['role'] as String?) ?? roleWire(Role.worker),
        (j['ready'] as bool?) ?? false,
        (j['paused'] as bool?) ?? false,
        (j['user_active'] as bool?) ?? false,
        (j['connected'] as bool?) ?? false,
        (j['last_bus_ack_id'] as num?)?.toInt() ?? 0,
        (j['bus_queue_len'] as num?)?.toInt() ?? 0,
        (j['idle_for_secs'] as num?)?.toInt() ?? 0,
        (j['topic'] as String?) ?? '',
        (j['visible'] as bool?) ?? true,
        (j['state'] as String?) ?? 'ready',
      );
}

/// A configured fleet slot for the sidebar (from GET /slots). `filled` = a live
/// worker is bound to it right now; an empty slot is rendered greyed so the
/// fleet's full capacity is always visible.
class SlotInfo {
  final String cwd;
  final String label;
  final bool filled;
  const SlotInfo(this.cwd, this.label, this.filled);
  static SlotInfo fromJson(Map<String, dynamic> j) => SlotInfo(
        (j['cwd'] as String?) ?? '',
        (j['label'] as String?) ?? '',
        j['filled'] == true,
      );
}

/// Fleet-wide bus telemetry for the NOSTROMO-LINK sidebar. `event` is non-null
/// for a newly-published event, null for a roster-only refresh. SIDEBAR-ONLY —
/// it is never injected into the pty and never acked.
class GlobalBusFeedCmd extends BrokerInbound {
  final BusEventSummary? event;
  final List<PaneRosterEntry> roster;
  GlobalBusFeedCmd(this.event, this.roster);
}

/// One rate-limit window (5h or weekly) for an account. `utilization` is a
/// percent (0..100); `resetsAtMs` is epoch ms (may be null).
class UsageWindow {
  final double utilization;
  final int? resetsAtMs;
  UsageWindow(this.utilization, this.resetsAtMs);

  static UsageWindow fromJson(Map<String, dynamic> j) => UsageWindow(
        (j['utilization'] as num?)?.toDouble() ?? 0.0,
        (j['resets_at_ms'] as num?)?.toInt(),
      );
}

/// One account's Max-plan usage, as projected into the ACCOUNTS panel. Carries
/// NO tokens — only derived numbers + labels.
class AccountUsage {
  final String accountKey;
  final String label;
  final String? email;
  final UsageWindow fiveHour;
  final UsageWindow sevenDay;
  final String subscriptionType;
  final bool isActive;

  /// False when the operator excluded this account from auto-swap target
  /// selection (the ENABLED/DISABLED toggle). Manual ACTIVATE still works.
  final bool autoEnabled;
  final int updatedAtMs;

  /// One of: fresh | stale | error | needs_login.
  final String state;
  AccountUsage(this.accountKey, this.label, this.email, this.fiveHour,
      this.sevenDay, this.subscriptionType, this.isActive, this.autoEnabled,
      this.updatedAtMs, this.state);

  static AccountUsage fromJson(Map<String, dynamic> j) => AccountUsage(
        (j['account_key'] as String?) ?? '',
        (j['label'] as String?) ?? '',
        j['email'] as String?,
        UsageWindow.fromJson(
            (j['five_hour'] as Map<String, dynamic>?) ?? const {}),
        UsageWindow.fromJson(
            (j['seven_day'] as Map<String, dynamic>?) ?? const {}),
        (j['subscription_type'] as String?) ?? '',
        (j['is_active'] as bool?) ?? false,
        (j['auto_enabled'] as bool?) ?? true,
        (j['updated_at_ms'] as num?)?.toInt() ?? 0,
        (j['state'] as String?) ?? 'fresh',
      );
}

/// Fleet-wide per-account usage snapshot for the controller's ACCOUNTS panel.
/// SIDEBAR-ONLY — never injected into the pty, never acked. `autoswap` mirrors
/// the broker's failover toggle.
class UsageFeedCmd extends BrokerInbound {
  final List<AccountUsage> accounts;
  final bool autoswap;
  UsageFeedCmd(this.accounts, this.autoswap);
}

/// Window-layout: the broker is saving a preset and wants this window's current
/// geometry. The term reads it natively and replies via `sendGeometry(reqId)`.
class QueryGeometryCmd extends BrokerInbound {
  final int reqId;
  QueryGeometryCmd(this.reqId);
}

/// Window-layout: apply a saved geometry to this window. `args` is already in
/// the camelCase shape the native `applyGeometry` method expects, so main.dart
/// can pass it straight through the window channel.
class ApplyGeometryCmd extends BrokerInbound {
  final Map<String, dynamic> args;
  ApplyGeometryCmd(this.args);
}

class BrokerClient {
  final String baseUrl;
  final String token;
  final String label;
  final String cwd;
  final Role role;
  /// C2b (Model A): register this pane as headless (stream-json worker) so the
  /// broker renders read_screen as a transcript, not a pty screen.
  final bool headless;
  int cols;
  int rows;

  String? _paneId;
  String? _reconnectToken;
  WebSocketChannel? _channel;
  StreamSubscription? _wsSub;
  Timer? _reconnectTimer;
  Timer? _heartbeatTimer;
  int _reconnectAttempt = 0;
  bool _stopped = false;
  DateTime? _lastUserInputAt;
  BrokerConnectionState _currentState = BrokerConnectionState.offline;

  /// Bulletproofing: every `_kHeartbeatInterval` ship a `{type:heartbeat}` so
  /// the broker's wedge-watchdog has *some* inbound traffic to reset its
  /// silence timer on, even when claude is fully idle and not producing
  /// output. If the Dart isolate is wedged, the timer doesn't fire — which
  /// is exactly the signal the broker uses to decide a force-close is
  /// warranted. See broker/src/ws.rs::run_socket watchdog.
  static const Duration _kHeartbeatInterval = Duration(seconds: 8);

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
    this.headless = false,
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
        body: jsonEncode(registerBody(
          label: label,
          cwd: cwd,
          cols: cols,
          rows: rows,
          role: role,
          headless: headless,
        )),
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
      _startHeartbeat();
    } catch (e) {
      // ignore: avoid_print
      print('[broker] ws connect error: $e');
      _scheduleReconnect();
    }
  }

  void _startHeartbeat() {
    _heartbeatTimer?.cancel();
    _heartbeatTimer = Timer.periodic(_kHeartbeatInterval, (_) {
      // No early-return on `_channel == null`: if the channel is gone we
      // want the underlying `_trySend` to surface that and trigger reconnect.
      _trySendJson('{"type":"heartbeat"}', 'heartbeat');
    });
  }

  /// Single ship-to-WS path. Centralised so any sink failure routes through
  /// the same reconnect path — preventing the silent-swallow pattern that
  /// allowed the 2026-05-13 wedge to persist for 26 hours.
  void _trySendJson(String json, String label) {
    final ch = _channel;
    if (ch == null) return;
    try {
      ch.sink.add(json);
    } catch (e) {
      // ignore: avoid_print
      print('[broker] sink.add($label) threw: $e — forcing reconnect');
      _forceLocalReconnect();
    }
  }

  /// Local reconnect: cancel current subscription + channel + heartbeat,
  /// schedule a fresh connect attempt. Called when our outbound sink
  /// is broken even though `_channel != null` — symptom of a half-broken
  /// WS that the OS-level TCP doesn't notice.
  void _forceLocalReconnect() {
    _heartbeatTimer?.cancel();
    _heartbeatTimer = null;
    _wsSub?.cancel();
    _wsSub = null;
    try {
      _channel?.sink.close();
    } catch (_) {/* already closed */}
    _channel = null;
    if (!_stopped) _scheduleReconnect();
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
        case 'headless_interrupt':
          _inbound.add(HeadlessInterruptCmd(
            (msg['request_id'] as String?) ?? '',
            (msg['line'] as String?) ?? '',
          ));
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
        case 'bus_event':
          _inbound.add(BusEventCmd(
            (msg['id'] as num?)?.toInt() ?? 0,
            (msg['from'] as String?) ?? '',
            (msg['kind'] as String?) ?? '',
            (msg['payload'] as String?) ?? '',
          ));
          break;
        case 'global_bus_feed':
          final ev = msg['event'];
          _inbound.add(GlobalBusFeedCmd(
            ev is Map<String, dynamic> ? BusEventSummary.fromJson(ev) : null,
            ((msg['roster'] as List?) ?? const [])
                .whereType<Map<String, dynamic>>()
                .map(PaneRosterEntry.fromJson)
                .toList(),
          ));
          break;
        case 'usage_feed':
          _inbound.add(UsageFeedCmd(
            ((msg['accounts'] as List?) ?? const [])
                .whereType<Map<String, dynamic>>()
                .map(AccountUsage.fromJson)
                .toList(),
            (msg['autoswap'] as bool?) ?? false,
          ));
          break;
        case 'spawn':
          _inbound.add(SpawnWorkerCmd(
            (msg['role'] as String?) ?? roleWire(Role.worker),
            (msg['cwd'] as String?) ?? '',
            (msg['label'] as String?) ?? '',
            (msg['hidden'] as bool?) ?? false,
            (msg['model'] as String?) ?? '',
            (msg['effort'] as String?) ?? '',
          ));
          break;
        case 'kill':
          _inbound.add(KillCmd());
          break;
        case 'set_visible':
          _inbound.add(SetVisibleCmd((msg['visible'] as bool?) ?? true));
          break;
        case 'set_model':
          _inbound.add(SetModelCmd((msg['model'] as String?) ?? ''));
          break;
        case 'set_effort':
          _inbound.add(SetEffortCmd((msg['effort'] as String?) ?? ''));
          break;
        case 'query_geometry':
          _inbound.add(QueryGeometryCmd((msg['req_id'] as num?)?.toInt() ?? 0));
          break;
        case 'apply_geometry':
          final d = (msg['display'] as Map?) ?? const {};
          _inbound.add(ApplyGeometryCmd({
            'displayId': (d['id'] as String?) ?? '',
            'displayName': (d['name'] as String?) ?? '',
            'displayWidth': (d['width'] as num?)?.toInt() ?? 0,
            'displayHeight': (d['height'] as num?)?.toInt() ?? 0,
            'xRel': (msg['x_rel'] as num?)?.toInt() ?? 0,
            'yRel': (msg['y_rel'] as num?)?.toInt() ?? 0,
            'w': (msg['w'] as num?)?.toInt() ?? 0,
            'h': (msg['h'] as num?)?.toInt() ?? 0,
            'absX': (msg['abs_x'] as num?)?.toInt() ?? 0,
            'absY': (msg['abs_y'] as num?)?.toInt() ?? 0,
          }));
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
    _heartbeatTimer?.cancel();
    _heartbeatTimer = null;
    _wsSub?.cancel();
    _wsSub = null;
    _channel = null;
    if (!_stopped) _scheduleReconnect();
  }

  // ----- Outbound ---------------------------------------------------------

  void shipOutput(Uint8List bytes) {
    _trySendJson(
      jsonEncode({'type': 'output', 'bytes_b64': base64.encode(bytes)}),
      'output',
    );
  }

  void shipScreen(String text, int cols, int rows) {
    _trySendJson(
      jsonEncode({'type': 'screen', 'cols': cols, 'rows': rows, 'text': text}),
      'screen',
    );
  }

  /// B5: report this term's window visibility to the broker (the source of
  /// truth for PaneState.visible + the sidebar roster). Called after the term
  /// hides/shows its own window (launch-hide or a SetVisible command).
  void reportVisibility(bool visible) {
    _trySendJson(
      jsonEncode({'type': 'visibility', 'visible': visible}),
      'visibility',
    );
  }

  /// GET the configured fleet slots (for the sidebar's greyed empty-slot rows).
  /// Best-effort: `[]` on any failure.
  Future<List<SlotInfo>> listSlots() async {
    try {
      final res =
          await http.get(Uri.parse('$baseUrl/slots'), headers: _jsonHeaders());
      if (res.statusCode != 200) return const [];
      final body = jsonDecode(res.body);
      final list = body is Map ? body['slots'] : null;
      if (list is! List) return const [];
      return list.whereType<Map<String, dynamic>>().map(SlotInfo.fromJson).toList();
    } catch (_) {
      return const [];
    }
  }

  /// Replace the configured fleet slots (the in-controller Fleet Slots dialog).
  /// PUTs to /slots; returns the saved slots (with fresh fill-state), or the
  /// input on failure.
  Future<List<SlotInfo>> setSlots(List<SlotInfo> slots) async {
    try {
      final res = await http.put(
        Uri.parse('$baseUrl/slots'),
        headers: _jsonHeaders(),
        body: jsonEncode({
          'slots': slots.map((s) => {'cwd': s.cwd, 'label': s.label}).toList(),
        }),
      );
      if (res.statusCode != 200) return slots;
      final body = jsonDecode(res.body);
      final list = body is Map ? body['slots'] : null;
      if (list is! List) return slots;
      return list.whereType<Map<String, dynamic>>().map(SlotInfo.fromJson).toList();
    } catch (_) {
      return slots;
    }
  }

  /// Manually spawn a worker into a slot (the controller sidebar's greyed
  /// empty-slot click). POSTs to /spawn; the broker forwards a Spawn to the
  /// resident controller term. `hidden` defaults true — every worker starts
  /// hidden (a visible window costs render CPU); reveal it from the sidebar's
  /// ◉/∅ toggle. Returns the broker's `{ok,...}` map, or `{ok:false}` on failure.
  Future<Map<String, dynamic>> spawnWorker(String cwd,
      {bool hidden = true}) async {
    try {
      final res = await http.post(
        Uri.parse('$baseUrl/spawn'),
        headers: _jsonHeaders(),
        body: jsonEncode({'cwd': cwd, 'hidden': hidden}),
      );
      if (res.statusCode != 200) return {'ok': false};
      final body = jsonDecode(res.body);
      return body is Map<String, dynamic> ? body : {'ok': false};
    } catch (_) {
      return {'ok': false};
    }
  }

  /// B5: hide/show ANOTHER pane's window (used by the controller-window
  /// sidebar's WORKERS controls). POSTs to the broker, which forwards a
  /// SetVisible to the target term. Returns true on 200.
  Future<bool> setPaneVisible(String paneId, bool visible) async {
    try {
      final res = await http.post(
        Uri.parse('$baseUrl/panes/$paneId/visible'),
        headers: _jsonHeaders(),
        body: jsonEncode({'visible': visible}),
      );
      return res.statusCode == 200;
    } catch (_) {
      return false;
    }
  }

  void markReady() {
    _trySendJson('{"type":"ready"}', 'ready');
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
    _trySendJson('{"type":"user_input_marker"}', 'user_input_marker');
  }

  /// Pushes a paused toggle to the broker. Broker stores authoritative state
  /// and echoes back via a Paused inbound — UI listens to that to update.
  void setPausedLocal(bool paused) {
    _trySendJson(
      jsonEncode({'type': 'paused', 'paused': paused}),
      'paused',
    );
  }

  /// Acknowledge a delivered bus event so the broker advances last_bus_ack_id
  /// and drops it from this pane's undelivered queue.
  void sendBusAck(int id) {
    _trySendJson(jsonEncode({'type': 'bus_ack', 'id': id}), 'bus_ack');
  }

  /// Controller-only: toggle usage-failover auto-swap (broker ignores it from a
  /// worker pane). The broker echoes the new state back via `UsageFeedCmd`.
  void setAutoSwap(bool enabled) {
    _trySendJson(
      jsonEncode({'type': 'set_auto_swap', 'enabled': enabled}),
      'set_auto_swap',
    );
  }

  /// Controller-only: swap the active login to `targetKey`'s account now.
  void swapAccount(String targetKey) {
    _trySendJson(
      jsonEncode({'type': 'swap_account', 'target_key': targetKey}),
      'swap_account',
    );
  }

  /// Controller-only: include/exclude an account from auto-swap target selection
  /// (the per-account ENABLED/DISABLED toggle).
  void setAccountAutoEnabled(String accountKey, bool enabled) {
    _trySendJson(
      jsonEncode({
        'type': 'set_account_auto_enabled',
        'account_key': accountKey,
        'enabled': enabled,
      }),
      'set_account_auto_enabled',
    );
  }

  /// Controller-only: forget an inactive account (the ACCOUNTS panel's REMOVE).
  /// The broker refuses the active account and rebroadcasts the usage feed.
  void removeAccount(String accountKey) {
    _trySendJson(
      jsonEncode({'type': 'remove_account', 'account_key': accountKey}),
      'remove_account',
    );
  }

  /// Reply to a `QueryGeometry` with this window's native geometry. `nativeGeom`
  /// is the map returned by the `getGeometry` window-channel method (camelCase);
  /// this translates it to the broker's snake_case wire shape.
  void sendGeometry(int reqId, Map<String, dynamic>? nativeGeom) {
    final g = nativeGeom ?? const {};
    Map<String, dynamic> fp(Object? v) {
      final m = (v is Map) ? v : const {};
      return {
        'id': (m['id'] ?? '').toString(),
        'name': (m['name'] ?? 'display').toString(),
        'width': (m['width'] as num?)?.toInt() ?? 0,
        'height': (m['height'] as num?)?.toInt() ?? 0,
        'origin_x': (m['originX'] as num?)?.toInt() ?? 0,
        'origin_y': (m['originY'] as num?)?.toInt() ?? 0,
      };
    }

    _trySendJson(
      jsonEncode({
        'type': 'geometry',
        'req_id': reqId,
        'display': fp(g['display']),
        'x_rel': (g['xRel'] as num?)?.toInt() ?? 0,
        'y_rel': (g['yRel'] as num?)?.toInt() ?? 0,
        'w': (g['w'] as num?)?.toInt() ?? 0,
        'h': (g['h'] as num?)?.toInt() ?? 0,
        'abs_x': (g['absX'] as num?)?.toInt() ?? 0,
        'abs_y': (g['absY'] as num?)?.toInt() ?? 0,
      }),
      'geometry',
    );
  }

  // ----- Window-layout presets (HTTP) -------------------------------------

  /// List saved preset names + the active one:
  /// `{ "presets": [..], "active": "work" | null }`.
  Future<Map<String, dynamic>> listLayouts() async {
    try {
      final res =
          await http.get(Uri.parse('$baseUrl/layouts'), headers: _jsonHeaders());
      if (res.statusCode != 200) {
        _logHttp('layouts', res);
        return {'presets': <String>[], 'active': null};
      }
      return jsonDecode(res.body) as Map<String, dynamic>;
    } catch (e) {
      // ignore: avoid_print
      print('[broker] listLayouts error: $e');
      return {'presets': <String>[], 'active': null};
    }
  }

  /// Save the whole fleet's current arrangement as `name`. The broker asks
  /// every connected pane for its geometry and writes the preset. Returns the
  /// broker's JSON (`saved` = windows captured, `panes_seen` = windows queried),
  /// or null on failure — the picker surfaces the counts so a partial/stale
  /// fleet (fewer captured than live) is obvious.
  Future<Map<String, dynamic>?> saveLayout(String name) async {
    try {
      final res = await http.post(
        Uri.parse('$baseUrl/layouts/${Uri.encodeComponent(name)}/save'),
        headers: _jsonHeaders(),
      );
      if (res.statusCode != 200) return null;
      return jsonDecode(res.body) as Map<String, dynamic>;
    } catch (e) {
      // ignore: avoid_print
      print('[broker] saveLayout error: $e');
      return null;
    }
  }

  /// Apply preset `name` to the whole fleet — matching windows snap to their
  /// saved display + position + size. Returns the broker's JSON (`applied` =
  /// windows moved, `entries` = windows in the preset, `panes_present` = live
  /// windows), or null on failure.
  Future<Map<String, dynamic>?> applyLayout(String name) async {
    try {
      final res = await http.post(
        Uri.parse('$baseUrl/layouts/${Uri.encodeComponent(name)}/apply'),
        headers: _jsonHeaders(),
      );
      if (res.statusCode != 200) return null;
      return jsonDecode(res.body) as Map<String, dynamic>;
    } catch (e) {
      // ignore: avoid_print
      print('[broker] applyLayout error: $e');
      return null;
    }
  }

  Future<Map<String, dynamic>?> deleteLayout(String name) async {
    try {
      final res = await http.delete(
        Uri.parse('$baseUrl/layouts/${Uri.encodeComponent(name)}'),
        headers: _jsonHeaders(),
      );
      if (res.statusCode != 200) return null;
      return jsonDecode(res.body) as Map<String, dynamic>;
    } catch (e) {
      // ignore: avoid_print
      print('[broker] deleteLayout error: $e');
      return null;
    }
  }

  void shipResize(int cols, int rows) {
    this.cols = cols;
    this.rows = rows;
    _trySendJson(
      jsonEncode({'type': 'resize', 'cols': cols, 'rows': rows}),
      'resize',
    );
  }

  Future<void> close() async {
    _stopped = true;
    _reconnectTimer?.cancel();
    _heartbeatTimer?.cancel();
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
