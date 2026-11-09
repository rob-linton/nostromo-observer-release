import 'dart:async';
import 'dart:convert';
import 'dart:io';
import 'dart:typed_data' show BytesBuilder;

import 'package:file_picker/file_picker.dart';
import 'package:flutter/material.dart';
import 'package:flutter/services.dart';
import 'package:flutter/gestures.dart';
import 'package:flutter_pty/flutter_pty.dart';
import 'package:http/http.dart' as http;
import 'package:xterm/xterm.dart';

import 'src/fatal_context.dart';
import 'src/harness_news.dart';
import 'src/ansi_sanitize.dart';
import 'src/auth.dart';
import 'src/broker_client.dart';
import 'src/claude_args.dart';
import 'src/docking.dart';
import 'src/docking_broker.dart';
import 'src/effort.dart';
import 'src/env.dart';
import 'src/headless_worker.dart';
import 'src/ready_detector.dart';
import 'src/recent_paths.dart';
import 'src/repaint_policy.dart';
import 'src/screen_serializer.dart';
import 'src/shortcuts.dart';
import 'src/ui/activity_banner.dart';
import 'src/ui/bus_sidebar.dart';
import 'src/ui/fleet_slots_dialog.dart';
import 'src/ui/help_sheet.dart';
import 'src/ui/layout_picker.dart';
import 'src/ui/transcript_view.dart';
import 'src/ui/mono_font.dart';
import 'src/ui/theme/nostromo_tokens.dart';
import 'src/ui/theme/theme_settings.dart';
import 'src/ui/theme/lcars_chrome.dart';

const _windowChannel = MethodChannel('net.ExampleCompany.term/window');

/// Linux/VNC scrollback: force the pty this many rows tall (see
/// _wrapTerminalScroll) so Claude Code renders that much transcript. Only used
/// when [_TerminalScreenState._forceTallTerminal] is true (legacy path).
const int _kTallRows = 200;

/// How many rows the term ships to the broker per screen snapshot (viewport +
/// preceding scrollback), so the MCP `read_screen` scraper always has up to this
/// many real lines of history — not just the ~30-50 rows on screen. See
/// [serializeRecent] and `_scheduleShipScreen`.
const int _kShipScreenLines = 200;

/// Broker base URL. Session-aware so multiple logged-in NOSTROMO instances can
/// coexist on one host: `term/startup.sh` derives `OBSERVER_TERM_BROKER_URL`
/// from `BROKER_BIND` (see repo-root `setup.sh` / `.env`), so each session's
/// term talks to its own broker port instead of a shared 8910. Falls back to
/// the single-instance default when the env var is absent (bare `flutter run`).
final String _brokerBaseUrl =
    Platform.environment['OBSERVER_TERM_BROKER_URL'] ?? 'http://127.0.0.1:8910';

/// Where a controller pane spawns `claude` — this observer repo, where CLAUDE.md
/// and the slash commands live. `term/startup.sh` exports OBSERVER_REPO_ROOT with
/// the repo root; fall back to the process cwd for a bare `flutter run` launched
/// from the checkout.
String _controllerCwd() =>
    Platform.environment['OBSERVER_REPO_ROOT'] ?? Directory.current.path;

/// The harness checkout a crew session's cost levers point at (its bin/ scripts),
/// or null when it cannot be found: the session then launches without them
/// rather than with broken paths. Only OBSERVER_REPO_ROOT counts here; a worker
/// window's own cwd is its lane's clone.
String? _harnessRootForCrew() {
  final root = Platform.environment['OBSERVER_REPO_ROOT'];
  if (root == null || root.isEmpty) return null;
  return File('$root/bin/nostromo-slice').existsSync() ? root : null;
}

/// A4 (NOSTROMO v3): when `OBSERVER_TERM_AUTOSTART` is truthy, the first window
/// boots straight into a controller pane instead of the launch screen — no
/// Spawn-controller / pick-dir / Spawn-worker dance. Any truthy value means
/// "controller"; `0`/`off`/`false`/`no`/empty disables it. `term/startup.sh`
/// sets it by default (opt out with `OBSERVER_TERM_AUTOSTART=0`). Two guards
/// keep extra windows from each starting a controller: `spawnAnotherTerm`
/// strips the var from the child env, and `_controllerAlreadyRegistered` skips
/// the autostart when the broker already has one.
bool _autostartController() {
  final v = (Platform.environment['OBSERVER_TERM_AUTOSTART'] ?? '')
      .trim()
      .toLowerCase();
  if (v.isEmpty) return false;
  return v != '0' && v != 'off' && v != 'false' && v != 'no';
}

/// True if the broker already has a controller pane registered (connected or
/// reconnecting). Best-effort: any failure (broker down, timeout, non-200)
/// returns false — the launch screen's token warning already covers a dead
/// broker, and a missed guard here is still caught by the env-strip in
/// `spawnAnotherTerm`.
Future<bool> _controllerAlreadyRegistered(String token) async {
  try {
    final res = await http.get(
      Uri.parse('$_brokerBaseUrl/panes?role=controller'),
      headers: {'Authorization': 'Bearer $token'},
    ).timeout(const Duration(seconds: 3));
    if (res.statusCode != 200) return false;
    final body = jsonDecode(res.body);
    return body is List && body.isNotEmpty;
  } catch (_) {
    return false;
  }
}

/// One configured fleet slot (from `GET /slots`) with live fill-state. A slot is
/// an allocated worker directory; the set defines the fleet's capacity,
/// independent of which workers are running (see broker `slots.rs`).
class FleetSlot {
  final String cwd;
  final String label;
  final bool filled;
  const FleetSlot({required this.cwd, required this.label, this.filled = false});
}

List<FleetSlot> _parseSlots(dynamic body) {
  final list = body is Map ? body['slots'] : null;
  if (list is! List) return const [];
  return list.whereType<Map>().map((m) {
    return FleetSlot(
      cwd: (m['cwd'] ?? '').toString(),
      label: (m['label'] ?? '').toString(),
      filled: m['filled'] == true,
    );
  }).toList();
}

/// GET the configured slots from the broker. Best-effort: `[]` on any failure.
/// Used by the launch screen's fleet-setup surface (B2) and to gate A4
/// autostart (no slots yet → show setup instead of booting the controller).
Future<List<FleetSlot>> fetchSlots(String token) async {
  try {
    final res = await http.get(
      Uri.parse('$_brokerBaseUrl/slots'),
      headers: {'Authorization': 'Bearer $token'},
    ).timeout(const Duration(seconds: 3));
    if (res.statusCode != 200) return const [];
    return _parseSlots(jsonDecode(res.body));
  } catch (_) {
    return const [];
  }
}

/// PUT the slot set to the broker (replace). Returns the saved slots (with
/// fresh fill-state) or the input list on failure.
Future<List<FleetSlot>> putSlots(String token, List<FleetSlot> slots) async {
  try {
    final res = await http.put(
      Uri.parse('$_brokerBaseUrl/slots'),
      headers: {
        'Authorization': 'Bearer $token',
        'Content-Type': 'application/json',
      },
      body: jsonEncode({
        'slots': slots.map((s) => {'cwd': s.cwd, 'label': s.label}).toList(),
      }),
    ).timeout(const Duration(seconds: 3));
    if (res.statusCode != 200) return slots;
    return _parseSlots(jsonDecode(res.body));
  } catch (_) {
    return slots;
  }
}

String? _lastWindowTitle;

Future<void> setWindowTitle(String title) async {
  // The OSC title ticks ~1/s (spinner, elapsed time) and often repeats; skip
  // the platform-channel round trip when nothing changed.
  if (title == _lastWindowTitle) return;
  _lastWindowTitle = title;
  try {
    await _windowChannel.invokeMethod('setTitle', title);
  } catch (_) {}
}

/// B5: hide/show this window natively (macOS `orderOut:` / Linux
/// `gtk_widget_hide`) without touching the pty or broker WS. A hidden worker
/// keeps running — still on the bus, still nudgeable.
Future<void> setWindowVisible(bool visible) async {
  try {
    await _windowChannel.invokeMethod('setVisible', visible);
  } catch (_) {}
}

/// B5: whether this process was spawned to start hidden (broker on-demand fleet
/// spawn seeds OBSERVER_TERM_SPAWN_HIDDEN=1).
bool _spawnHidden() {
  final v =
      (Platform.environment['OBSERVER_TERM_SPAWN_HIDDEN'] ?? '').trim();
  return v == '1' || v.toLowerCase() == 'true';
}

/// Model A (Phase C): worker headless mode. WORKER panes run `claude` headless
/// (stream-json) via a HeadlessWorker instead of a pty. **Default ON** (Phase C
/// complete + verified 2026-09-04 — spawn/kill/render/drive/model+effort
/// inheritance/categorization all proven; C4 account_uuid swap PASSED). Opt OUT
/// with `OBSERVER_TERM_HEADLESS=0` (or false/off/no) in repo-root `.env` to fall
/// back to the legacy pty screen-scraping path. Controllers are always
/// interactive pty (unchanged).
bool _headlessEnabled() {
  final v = Platform.environment['OBSERVER_TERM_HEADLESS']?.trim().toLowerCase();
  if (v == null) return true; // default ON
  return !(v == '0' || v == 'false' || v == 'off' || v == 'no' || v.isEmpty);
}

/// The `--effort` level every `claude` this term spawns launches with — the XO
/// (controller pty), pty workers and headless workers alike — or null to pass
/// NO `--effort` flag (session/account default). Set by the repo-root `.env`
/// lever `OBSERVER_TERM_EFFORT` (default `high`; see [resolveSpawnEffort] in
/// src/effort.dart for the accepted values and the legacy
/// `OBSERVER_TERM_ULTRACODE=0` back-compat), or — for a broker-spawned worker —
/// the XO's level seeded at spawn. A worker then follows later XO changes via
/// SetEffortCmd (broker `effort_relay.rs`).
///
/// Resolved once per process (a top-level final is lazily initialised on first
/// read): the env cannot change under a running process, and resolving once
/// means an invalid value warns once rather than on every spawn / recovery.
final String? _spawnEffortLevel = resolveSpawnEffort(Platform.environment);
String? _spawnEffort() => _spawnEffortLevel;

/// Swap the dock icon to a subtly different variant for controller windows.
/// Called once on TerminalScreen init; the default app icon is the worker
/// variant, so worker panes don't need to call this.
Future<void> setDockIcon(String variant) async {
  try {
    await _windowChannel.invokeMethod('setDockIcon', variant);
  } catch (_) {}
}

/// Read this window's current geometry (frame + display fingerprint + all
/// connected displays) for "save layout". Returns null if the native side isn't
/// available. Coordinates are top-left global (native normalizes them).
Future<Map<String, dynamic>?> getWindowGeometry() async {
  try {
    final res = await _windowChannel.invokeMethod('getGeometry');
    if (res is Map) return Map<String, dynamic>.from(res);
  } catch (_) {}
  return null;
}

/// Move/resize this window to a saved geometry for "apply layout". `args` is the
/// camelCase map the native `applyGeometry` method expects.
Future<void> applyWindowGeometry(Map<String, dynamic> args) async {
  try {
    await _windowChannel.invokeMethod('applyGeometry', args);
  } catch (_) {}
}

String cwdLabel(String cwd) {
  final home = Platform.environment['HOME'];
  if (home != null && cwd.startsWith(home)) {
    return '~${cwd.substring(home.length)}';
  }
  return cwd;
}

/// Strips ANSI SGR bold attribute (parameter `1` and the `22` "not-bold"
/// reset) from a chunk of pty bytes before they reach xterm.dart. xterm.dart
/// 4.0 hard-wires SGR-1 to FontWeight.bold with no override knob, and Claude
/// Code emits SGR-1 on most of its output, so without this filter every
/// line renders bold.
///
/// HOWEVER: in many terminals, SGR-1 also brightens the basic colors
/// (30-37 → bright variants 90-97, 40-47 → 100-107). If we naively drop
/// the `1`, sequences like `\x1b[1;33m` (bold yellow, which Claude uses
/// for emphasis) decay to `\x1b[33m` (dim yellow), giving the whole UI a
/// muted/washed-out look. So when `1` is present alongside a basic color,
/// we PROMOTE the color to bright before dropping the `1`.
///
/// Bypass entirely with `TERM_KEEP_BOLD=1` if you ever want raw weights back.
final _sgrCsi = RegExp(r'\x1B\[([\d;]*)m');
final _stripBold =
    Platform.environment['TERM_KEEP_BOLD'] != '1'; // default: strip

String stripSgrBold(String chunk) {
  if (!_stripBold) return chunk;
  return chunk.replaceAllMapped(_sgrCsi, (m) {
    final raw = m.group(1) ?? '';
    if (raw.isEmpty) return m.group(0)!; // `\x1b[m` = reset all, keep as-is
    final params = raw.split(';');
    final hasBold = params.contains('1');
    final kept = <String>[];
    for (final p in params) {
      if (p == '1' || p == '22') continue; // drop bold + not-bold-reset
      if (hasBold) {
        final n = int.tryParse(p);
        if (n != null) {
          // Promote basic fg/bg to bright variants so the eye still
          // perceives "this was meant to stand out".
          if (n >= 30 && n <= 37) {
            kept.add((n + 60).toString());
            continue;
          }
          if (n >= 40 && n <= 47) {
            kept.add((n + 60).toString());
            continue;
          }
        }
      }
      kept.add(p);
    }
    if (kept.isEmpty) return ''; // pure bold/un-bold sequence → drop entirely
    return '\x1B[${kept.join(';')}m';
  });
}

/// Spawns another `term` instance as a sibling process. Inherits the current
/// process env (so PATH still resolves `claude`), runs detached so this
/// window stays independent. Cmd+T binding in both LaunchScreen and
/// TerminalScreen invokes this.
Future<void> spawnAnotherTerm(
    {Role? role,
    String? cwd,
    String? label,
    bool hidden = false,
    String? model,
    String? effort}) async {
  try {
    // Always start from a clean copy of the env with the routing flags stripped
    // (`environment` merges over the parent by default, so we must pass the full
    // env explicitly with includeParentEnvironment:false). Strip A4's autostart
    // and any inherited B3 spawn seed so a plain Ctrl+Shift+T child lands on the
    // launch screen — never re-boots this pane's role.
    final env = Map<String, String>.from(Platform.environment)
      ..remove('OBSERVER_TERM_AUTOSTART')
      ..remove('OBSERVER_TERM_SPAWN_ROLE')
      ..remove('OBSERVER_TERM_SPAWN_CWD')
      ..remove('OBSERVER_TERM_SPAWN_LABEL')
      ..remove('OBSERVER_TERM_SPAWN_HIDDEN')
      ..remove('OBSERVER_TERM_SPAWN_MODEL')
      ..remove(kSpawnSeedEffortEnvVar);
    // B3: a broker-commanded spawn seeds the child to boot straight into the
    // requested pane (bypassing the launch screen). B5: hidden starts it with
    // its window ordered out.
    if (cwd != null && cwd.trim().isNotEmpty) {
      env['OBSERVER_TERM_SPAWN_ROLE'] = roleWire(role ?? Role.worker);
      env['OBSERVER_TERM_SPAWN_CWD'] = cwd;
      if (label != null && label.trim().isNotEmpty) {
        env['OBSERVER_TERM_SPAWN_LABEL'] = label;
      }
      if (hidden) {
        env['OBSERVER_TERM_SPAWN_HIDDEN'] = '1';
      }
      // Phase C: pass the controller's model down so the new worker inherits it.
      if (model != null && model.trim().isNotEmpty) {
        env['OBSERVER_TERM_SPAWN_MODEL'] = model;
      }
      // …and the controller's current effort level, so it launches at it
      // (resolveSpawnEffort prefers a valid seed over OBSERVER_TERM_EFFORT).
      if (effort != null && effort.trim().isNotEmpty) {
        env[kSpawnSeedEffortEnvVar] = effort.trim();
      }
    }
    await Process.start(
      Platform.resolvedExecutable,
      const [],
      mode: ProcessStartMode.detached,
      environment: env,
      includeParentEnvironment: false,
    );
  } catch (e) {
    // ignore: avoid_print
    print('[term] failed to spawn another instance: $e');
  }
}

class SpawnAnotherIntent extends Intent {
  const SpawnAnotherIntent();
}

/// Open the window-layout preset picker (save / apply named arrangements).
class LayoutIntent extends Intent {
  const LayoutIntent();
}

/// Open the NOSTROMO quick-reference sheet (⌘/ · Ctrl+Shift+/).
class HelpIntent extends Intent {
  const HelpIntent();
}

/// Open the Fleet Slots editor (⌘K · Ctrl+Shift+K) — controller only.
class FleetSlotsIntent extends Intent {
  const FleetSlotsIntent();
}

/// Cycle the visual skin crt ↔ lcars (⌘Y · Ctrl+Shift+Y) — OP-4 PR-2.
class ThemeCycleIntent extends Intent {
  const ThemeCycleIntent();
}

/// Toggle the skin and persist the choice. The app root's ValueListenableBuilder
/// rebuilds MaterialApp with the new tokens, so the whole window re-themes.
void cycleThemeSkin() {
  ThemeSettings.save(cycleNostromoSkin());
}

// Terminal color theme — moved to the token seam (PR-1, OP-4). The CRT skin's
// `terminal` is the exact same VS-Code-derived palette as before (foreground
// bumped to pure white for readability), so the terminal renders byte-
// identically; only `NostromoTokens.<skin>.terminal` swaps per skin. See
// `src/ui/theme/nostromo_tokens.dart`.

/// A `Sink&lt;String&gt;` that fires its callback synchronously on every `add` call.
/// Used to bridge `Utf8Decoder.startChunkedConversion`'s incremental decode
/// output to the terminal. Unlike `StringConversionSink.withCallback`
/// (which accumulates and only emits on close), this passes through
/// per-fragment so the terminal updates as bytes arrive.
class _PerAddStringSink implements Sink<String> {
  final void Function(String chunk) _onChunk;
  _PerAddStringSink(this._onChunk);

  @override
  void add(String data) => _onChunk(data);

  @override
  void close() {}
}

void main() async {
  if (!const bool.fromEnvironment('NOSTROMO_LIVE_OPT_IN')) {
    runApp(const Directionality(
      textDirection: TextDirection.ltr,
      child: Center(child: Text('NOSTROMO review • Live connections disabled. See the README for the offline demo.')),
    ));
    return;
  }
  // Resolve + activate the persisted skin (default crt) before the first frame,
  // so every chrome getter reads the right NostromoTokens from boot (PR-1, OP-4).
  WidgetsFlutterBinding.ensureInitialized();
  await ThemeSettings.init();
  runApp(const TermApp());
}

class TermApp extends StatelessWidget {
  const TermApp({super.key});

  @override
  Widget build(BuildContext context) {
    // Rebuild the whole app when the skin changes (⌘Y / Ctrl+Shift+Y), so a live
    // theme swap re-themes the window without relaunch (OP-4 PR-2). The chrome
    // reads the nostromoTokens global, so a top-level rebuild re-resolves it.
    return ValueListenableBuilder<NostromoSkin>(
      valueListenable: nostromoSkinListenable,
      builder: (context, skin, _) => MaterialApp(
        title: 'term',
        debugShowCheckedModeBanner: false,
        // Carry the active skin's tokens on ThemeData so widgets can also read
        // them via Theme.of(context).extension<NostromoTokens>() (PR-1, OP-4).
        theme: ThemeData.dark(useMaterial3: true)
            .copyWith(extensions: [nostromoTokens]),
        // B3: a broker-commanded spawn seeds OBSERVER_TERM_SPAWN_* in this
        // process's env; if present, boot straight into that pane, bypassing the
        // launch screen. Otherwise the launch screen (which handles A4 autostart).
        home: _seededSpawnHome() ?? const LaunchScreen(),
      ),
    );
  }
}

/// B3: if this process was forked by a broker `Spawn` (the launcher term seeds
/// OBSERVER_TERM_SPAWN_CWD/ROLE/LABEL), return the pane to boot directly.
Widget? _seededSpawnHome() {
  final cwd = Platform.environment['OBSERVER_TERM_SPAWN_CWD'];
  if (cwd == null || cwd.trim().isEmpty) return null;
  final role = roleFromWire(Platform.environment['OBSERVER_TERM_SPAWN_ROLE']);
  final rawLabel = (Platform.environment['OBSERVER_TERM_SPAWN_LABEL'] ?? '').trim();
  final label = rawLabel.isEmpty
      ? cwd.split('/').where((e) => e.isNotEmpty).lastOrNull ?? cwd
      : rawLabel;
  // Phase C: the controller's model to inherit (seeded by the launcher term).
  final model = (Platform.environment['OBSERVER_TERM_SPAWN_MODEL'] ?? '').trim();
  return TerminalScreen(role: role, cwd: cwd, label: label, model: model);
}

// ============================================================================
// Launch screen — pick role, pick cwd
// ============================================================================

class LaunchScreen extends StatefulWidget {
  const LaunchScreen({super.key});

  @override
  State<LaunchScreen> createState() => _LaunchScreenState();
}

class _LaunchScreenState extends State<LaunchScreen> {
  String? _brokerWarning;
  // B2: configured fleet slots + a cached token for the slot GET/PUT calls.
  List<FleetSlot> _slots = [];
  String? _token;
  bool _busySlots = false;

  @override
  void initState() {
    super.initState();
    setWindowTitle('term');
    _bootstrap();
  }

  Future<void> _bootstrap() async {
    final tok = await BrokerAuth.readToken();
    final slots = tok != null ? await fetchSlots(tok) : <FleetSlot>[];
    if (!mounted) return;
    setState(() {
      _token = tok;
      _slots = slots;
      _brokerWarning = tok == null
          ? 'broker token not found at ${BrokerAuth.tokenPathHint()} — '
              'start broker first (./broker/startup.sh)'
          : null;
    });
    // A4 + B2: on launch, boot straight into a controller pane — but only once
    // the fleet has been set up. With no slots configured yet, stay on this
    // (fleet-setup) screen so the operator allocates worker slots first. Extra
    // windows still land here because the broker already has a controller.
    if (tok != null && _autostartController() && slots.isNotEmpty) {
      if (await _controllerAlreadyRegistered(tok)) return;
      if (!mounted) return;
      _spawnController();
    }
  }

  /// Add a directory as a fleet slot (B2). The broker normalizes + basenames
  /// the label, so an empty label is fine here.
  Future<void> _addSlotDir({String? presetCwd}) async {
    final tok = _token;
    if (tok == null) return;
    final cwd = presetCwd ??
        await FilePicker.getDirectoryPath(
          dialogTitle: 'Pick a crew slot directory',
        );
    if (cwd == null || !mounted) return;
    final norm = cwd.replaceAll(RegExp(r'/+$'), '');
    if (_slots.any((s) => s.cwd == norm)) return;
    final next = [..._slots, FleetSlot(cwd: cwd, label: '')];
    setState(() => _busySlots = true);
    final saved = await putSlots(tok, next);
    await RecentPaths.push(cwd);
    if (!mounted) return;
    setState(() {
      _slots = saved;
      _busySlots = false;
    });
  }

  Future<void> _removeSlot(String cwd) async {
    final tok = _token;
    if (tok == null) return;
    final next = _slots.where((s) => s.cwd != cwd).toList();
    setState(() => _busySlots = true);
    final saved = await putSlots(tok, next);
    if (!mounted) return;
    setState(() {
      _slots = saved;
      _busySlots = false;
    });
  }

  void _spawnController() {
    _go(Role.controller, _controllerCwd(), 'ctrl');
  }

  void _go(Role role, String cwd, String label) {
    Navigator.of(context).pushReplacement(
      MaterialPageRoute(
        builder: (_) => TerminalScreen(role: role, cwd: cwd, label: label),
      ),
    );
  }

  @override
  Widget build(BuildContext context) {
    return Shortcuts(
      shortcuts: {
        appShortcut(LogicalKeyboardKey.keyT): const SpawnAnotherIntent(),
        appShortcut(LogicalKeyboardKey.keyL): const LayoutIntent(),
        appShortcut(LogicalKeyboardKey.keyY): const ThemeCycleIntent(),
        appShortcut(LogicalKeyboardKey.slash): const HelpIntent(),
      },
      child: Actions(
        actions: {
          SpawnAnotherIntent: CallbackAction<SpawnAnotherIntent>(
            onInvoke: (_) {
              spawnAnotherTerm();
              return null;
            },
          ),
          LayoutIntent: CallbackAction<LayoutIntent>(
            onInvoke: (_) {
              _openLayoutPicker();
              return null;
            },
          ),
          ThemeCycleIntent: CallbackAction<ThemeCycleIntent>(
            onInvoke: (_) {
              cycleThemeSkin();
              return null;
            },
          ),
          HelpIntent: CallbackAction<HelpIntent>(
            onInvoke: (_) {
              showNostromoHelp(context);
              return null;
            },
          ),
        },
        child: Focus(
          autofocus: true,
          child: _buildScaffold(),
        ),
      ),
    );
  }

  /// Open the layout picker. The launch screen has no registered pane, so it
  /// builds a throwaway `BrokerClient` purely to reach the layout HTTP calls
  /// (they only need the base URL + token; no pane registration happens).
  Future<void> _openLayoutPicker() async {
    final token = await BrokerAuth.readToken();
    if (token == null || !mounted) return;
    final api = BrokerClient(
      baseUrl: _brokerBaseUrl,
      token: token,
      label: '',
      cwd: '',
      role: Role.worker,
      cols: 0,
      rows: 0,
    );
    if (!mounted) return;
    await showLayoutPicker(
      context,
      list: api.listLayouts,
      save: api.saveLayout,
      apply: api.applyLayout,
      remove: api.deleteLayout,
    );
  }

  /// The fleet-slots surface (B2): the allocated worker dirs = capacity.
  Widget _fleetSlotsSection() {
    final filled = _slots.where((s) => s.filled).length;
    return Container(
      padding: const EdgeInsets.all(16),
      decoration: BoxDecoration(
        color: Colors.white.withValues(alpha: 0.04),
        borderRadius: BorderRadius.circular(8),
        border: Border.all(color: Colors.white12),
      ),
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.stretch,
        children: [
          Row(
            children: [
              const Text('CREW SLOTS',
                  style: TextStyle(
                      letterSpacing: 2,
                      fontSize: 12,
                      fontWeight: FontWeight.w700,
                      color: Colors.white70)),
              const SizedBox(width: 10),
              Text('${_slots.length} allocated · $filled running',
                  style: const TextStyle(fontSize: 11, color: Colors.white38)),
              const Spacer(),
              if (_busySlots)
                const SizedBox(
                    width: 12,
                    height: 12,
                    child: CircularProgressIndicator(strokeWidth: 2)),
            ],
          ),
          const SizedBox(height: 6),
          const Text(
            'Crew directories the XO manages. The XO spins '
            'crew up and down within these slots.',
            style: TextStyle(fontSize: 11, color: Colors.white38, height: 1.4),
          ),
          const SizedBox(height: 12),
          if (_slots.isEmpty)
            const Padding(
              padding: EdgeInsets.symmetric(vertical: 8),
              child: Text('No slots yet — add the repos your crew run in.',
                  style: TextStyle(
                      color: Colors.white54, fontStyle: FontStyle.italic)),
            )
          else
            ..._slots.map(_slotTile),
          const SizedBox(height: 10),
          Row(
            children: [
              Expanded(
                child: OutlinedButton.icon(
                  onPressed: _busySlots ? null : () => _addSlotDir(),
                  icon: const Icon(Icons.add),
                  label: const Padding(
                    padding: EdgeInsets.symmetric(vertical: 8),
                    child: Text('Add crew slot'),
                  ),
                ),
              ),
              const SizedBox(width: 12),
              Expanded(
                child: FilledButton.icon(
                  onPressed: _busySlots ? null : _spawnController,
                  icon: const Icon(Icons.play_arrow),
                  label: const Padding(
                    padding: EdgeInsets.symmetric(vertical: 8),
                    child: Text('Start XO'),
                  ),
                ),
              ),
            ],
          ),
        ],
      ),
    );
  }

  Widget _slotTile(FleetSlot s) => Padding(
        padding: const EdgeInsets.symmetric(vertical: 3),
        child: Row(
          children: [
            Container(
              width: 8,
              height: 8,
              margin: const EdgeInsets.only(right: 10),
              decoration: BoxDecoration(
                color: s.filled ? nostromoTokens.text : Colors.white24,
                shape: BoxShape.circle,
              ),
            ),
            Expanded(
              child: Text(cwdLabel(s.cwd),
                  style: const TextStyle(
                      fontFamily: kMonoFontFamily,
                      fontFamilyFallback: kMonoFontFallback,
                      fontSize: 12)),
            ),
            if (s.label.isNotEmpty)
              Padding(
                padding: const EdgeInsets.only(left: 8),
                child: Text(s.label,
                    style:
                        const TextStyle(fontSize: 11, color: Colors.white38)),
              ),
            IconButton(
              icon: const Icon(Icons.close, size: 14),
              tooltip: 'Remove slot',
              onPressed: _busySlots ? null : () => _removeSlot(s.cwd),
            ),
          ],
        ),
      );

  Widget _buildScaffold() {
    return Scaffold(
      bottomNavigationBar: _ShortcutBar(shortcuts: [
        (keys: appShortcutLabel('T'), label: 'new term'),
        (keys: appShortcutLabel('L'), label: 'layouts'),
        (keys: appShortcutLabel('/'), label: 'help'),
      ]),
      body: Center(
        child: ConstrainedBox(
          constraints: const BoxConstraints(maxWidth: 560),
          child: Padding(
            padding: const EdgeInsets.all(24),
            child: Column(
              mainAxisSize: MainAxisSize.min,
              crossAxisAlignment: CrossAxisAlignment.stretch,
              children: [
                const Text('NOSTROMO',
                    style: TextStyle(
                        fontSize: 28,
                        fontWeight: FontWeight.w600,
                        letterSpacing: 3),
                    textAlign: TextAlign.center),
                const SizedBox(height: 4),
                const Text('fleet console',
                    style: TextStyle(color: Colors.white70, letterSpacing: 1),
                    textAlign: TextAlign.center),
                if (_brokerWarning != null) ...[
                  const SizedBox(height: 16),
                  Container(
                    padding: const EdgeInsets.all(12),
                    decoration: BoxDecoration(
                      color: Colors.amber.shade900.withValues(alpha: 0.35),
                      borderRadius: BorderRadius.circular(6),
                    ),
                    child: Text(_brokerWarning!),
                  ),
                ],
                if (_brokerWarning == null) ...[
                  const SizedBox(height: 24),
                  _fleetSlotsSection(),
                ],
              ],
            ),
          ),
        ),
      ),
    );
  }
}

// ============================================================================
// Terminal screen — pty + broker wiring
// ============================================================================

class TerminalScreen extends StatefulWidget {
  final Role role;
  final String cwd;
  final String label;

  /// Phase C: the controller's model DISPLAY (e.g. "Opus 4.8") this worker should
  /// inherit at spawn. Empty = account default. Resolved to a `--model` arg in
  /// `_startHeadless`. Only meaningful for a broker-spawned worker (seeded via
  /// OBSERVER_TERM_SPAWN_MODEL); a hand-launched pane leaves it empty.
  final String model;
  const TerminalScreen({
    super.key,
    required this.role,
    required this.cwd,
    required this.label,
    this.model = '',
  });

  @override
  State<TerminalScreen> createState() => _TerminalScreenState();
}

class _TerminalScreenState extends State<TerminalScreen> {
  late final Terminal _terminal;
  late final TerminalController _termCtrl;
  late final ScrollController _scrollCtrl;
  // When true, Linux panes force the pty tall (_kTallRows) and scroll history
  // with the Flutter outer-scrollable in _wrapTerminalScroll. This was the
  // workaround for the alt-screen/`fullscreen` renderer having no scrollback and
  // the wheel not reaching the app over VNC. Now that panes run the `tui:
  // default` renderer, xterm.dart keeps a real scrollback buffer and the wheel
  // scrolls it natively, so this defaults to false: the terminal renders at the
  // true pane size (autoResize) and _wrapTerminalScroll is a passthrough. The
  // tall-pty machinery below is kept (inert) until native scroll is confirmed
  // sufficient in the field, then it can be deleted. Flip to true to restore the
  // old behaviour.
  final bool _forceTallTerminal = false;
  late final ScrollController _outerScrollCtrl; // Linux tall-terminal scroll
  bool _didTermInitialScroll = false;
  Size? _cellSize;
  int _termCols = -1;
  late final ReadyDetector _ready;
  BrokerClient? _broker;
  Pty? _pty;
  StreamSubscription? _outputSub;
  StreamSubscription? _inboundSub;
  StreamSubscription? _stateSub;
  ByteConversionSink? _utf8ByteSink;
  // Write-coalescing buffer. Under heavy output (Claude streaming long tool
  // results), feeding every pty chunk straight to `_terminal.write` saturates
  // the UI thread — ANSI parsing + buffer updates + repaint per chunk. We
  // accumulate decoded strings into _pendingWrite and flush at most once
  // per ~16 ms (~60 fps). To prevent unbounded growth during a session-
  // resume flood, we also force-flush whenever the buffer exceeds 16 KB.
  // Each flush splits large batches into ~8 KB sub-writes with event-loop
  // yields between them, so the terminal stays responsive even when the
  // total batch is in the megabytes.
  final StringBuffer _pendingWrite = StringBuffer();
  // Trailing incomplete CSI held back by sanitizeXtermAnsi across flushes.
  String _ansiCarry = '';
  Timer? _writeFlushTimer;
  // Adaptive flush: output after a quiet gap (keystroke echo, a single status
  // redraw) flushes on the next ~60 fps frame so typing stays snappy; SUSTAINED
  // output (claude streaming) flushes at most ~30 fps while the operator is
  // typing and 5 fps otherwise. Every flush repaints the whole window
  // (xterm.dart redraws every cell), so the flush rate sets the term's CPU.
  //
  // Why unattended output is capped at 5×/s: Claude's spinner and agent rows
  // redraw 10-18×/s, and on the GPU-less Linux box every repaint is a
  // software (llvmpipe) raster of the whole window, which kept the XO term at
  // 60-200% CPU. Policy and numbers: TermFlushPolicy (src/repaint_policy.dart).
  static const _writeFlushInterval = TermFlushPolicy.quietDelay;
  int _lastFlushMs = 0;
  int _lastUserInputMs = 0;

  Duration _nextFlushDelay() => TermFlushPolicy.nextDelay(
        nowMs: DateTime.now().millisecondsSinceEpoch,
        lastFlushMs: _lastFlushMs,
        lastUserInputMs: _lastUserInputMs,
      );

  // Raw pty bytes for the broker, coalesced so a burst ships as ONE WebSocket
  // frame per ~16 ms instead of one base64+JSON frame per 1 KB pty read.
  final BytesBuilder _shipBuf = BytesBuilder(copy: false);
  Timer? _shipTimer;
  static const _shipFlushBytes = 64 * 1024;

  void _queueShipOutput(Uint8List bytes) {
    _shipBuf.add(bytes);
    if (_shipBuf.length >= _shipFlushBytes) {
      _flushShipOutput();
      return;
    }
    _shipTimer ??= Timer(_writeFlushInterval, _flushShipOutput);
  }

  void _flushShipOutput() {
    _shipTimer?.cancel();
    _shipTimer = null;
    if (_shipBuf.isEmpty) return;
    _broker?.shipOutput(_shipBuf.takeBytes());
  }
  static const _writeFlushThresholdBytes = 16 * 1024;
  static const _maxSyncWriteBytes = 8 * 1024;
  bool _flushing = false;
  Timer? _screenDebounce;
  int _cols = 100;
  int _rows = 32;
  bool _paused = false;

  /// DOCKING panel pairing surface (H11) — built for the XO (controller) window
  /// only, once the mint + bearer tokens are read. Null on crew panes and until
  /// the broker's `mint.token` exists.
  DockingApi? _dockingApi;
  // B5: this window's current visibility (source of truth reported to the
  // broker). Starts hidden only for a seeded-hidden fleet spawn.
  bool _windowVisible = true;
  BrokerConnectionState _connState = BrokerConnectionState.offline;
  String? _paneId;
  final BusSidebarModel _busModel = BusSidebarModel();
  // Cmd+B cycles the NOSTROMO-LINK sidebar through three modes:
  //   docked     — 312px rail beside the terminal (default)
  //   fullscreen — sidebar fills the content area; terminal kept ALIVE at its
  //                docked size underneath (no pty resize churn)
  //   hidden     — terminal full-width, no sidebar
  _SidebarMode _sidebarMode = _SidebarMode.docked;
  // The CURRENT DIRECTIVE banner shows the latest PROMPT submitted to this pane
  // (orchestrator-injected or human-typed), NOT the OSC title — the OSC title
  // ticks every second (spinner/elapsed-time) and would re-animate constantly.
  String _activity = '';
  final StringBuffer _inputBuf = StringBuffer(); // accumulates local keystrokes until Enter
  // Freeze/hold: ⌘S pauses output to the terminal so you can scroll/read history
  // without the buffer trimming under you. Buffered output flushes on resume.
  bool _held = false;
  final StringBuffer _heldBuffer = StringBuffer();
  static const _heldBufferCap = 1024 * 1024; // keep at most ~1MB while held
  Timer? _heldKeepalive;
  // Controller-only: low-frequency poll of GET /slots so the sidebar can render
  // empty slots greyed (fleet capacity always visible).
  Timer? _slotPollTimer;
  // C2b (Model A): non-null when this worker runs headless (stream-json) instead
  // of a pty. The term owns the process; broker Input→sendTurn, Kill→stop().
  HeadlessWorker? _headless;
  StreamSubscription? _headlessRawSub;
  StreamSubscription? _headlessEventSub;
  // True once a headless worker has started + been marked ready. Headless panes
  // have no pty ReadyDetector, so this — not `_ready.isReady` — is what re-asserts
  // readiness on a broker reconnect (else a surviving worker is stuck ready=false).
  bool _headlessReady = false;
  // C3: the hybrid transcript render for a headless worker (non-null ⇒ this
  // pane shows TranscriptView instead of the xterm TerminalView).
  TranscriptModel? _transcript;

  @override
  void initState() {
    super.initState();
    // Smaller maxLines than before (was 10000). At ~120 cols / 32 rows per
    // viewport, 2500 lines = ~80 screens of scrollback — plenty. Smaller
    // buffer = less per-write bookkeeping when xterm.dart trims old lines.
    _terminal = Terminal(maxLines: 2500);
    _termCtrl = TerminalController();
    _scrollCtrl = ScrollController();
    _outerScrollCtrl = ScrollController();
    _ready = ReadyDetector(_onReady);
    // v3: the orchestrator loop is started/stopped via /nostromo-standup and
    // /nostromo-standdown — NOT a pane pause — so the controller no longer
    // starts paused and has no loop-stopped/running indicator (both redundant).
    if (widget.role == Role.controller) {
      // Nostromo dock icons: amber for the controller, phosphor-green for
      // workers (the green variant is also the static AppIcon, but set it
      // explicitly so the role is unambiguous in the dock).
      setDockIcon(roleWire(Role.controller));
    } else {
      setDockIcon(roleWire(Role.worker));
      // B5: a broker on-demand fleet spawn starts hidden — order the window out
      // once it's mapped (pty + WS keep running). The operator reveals it from
      // the sidebar or with set_worker_visible.
      if (_spawnHidden()) {
        _windowVisible = false;
        _busModel.setWindowVisible(false);
        WidgetsBinding.instance.addPostFrameCallback((_) {
          Future.delayed(const Duration(milliseconds: 120),
              () => _applyWindowVisible(false));
        });
      }
    }
    // Controller's TRAFFIC LOG shows the whole fleet; a worker's shows only its
    // own bus traffic. (ROSTER stays fleet-wide for both.)
    _busModel.configureView(
        label: widget.label, fleet: widget.role == Role.controller);
    setWindowTitle(_titleString());
    _bootstrap();
  }

  String _titleString({String? oscTitle}) {
    // Display word only — the window title has no parser reading it (§9.3).
    final roleStr = roleDisplay(widget.role);
    // Controllers no longer show a loop indicator (v3: the loop is
    // /nostromo-standup-controlled). Workers still show ⏸ when hard-paused.
    final pauseStr = (widget.role == Role.worker && _paused) ? ' · ⏸' : '';
    final base =
        '[$roleStr ${widget.label}] · ${cwdLabel(widget.cwd)}$pauseStr';
    if (oscTitle != null && oscTitle.isNotEmpty) return '$base · $oscTitle';
    return base;
  }

  /// H11: build the real DOCKING pairing surface for the XO window. Reads the
  /// term-only mint token (never in the pane env) + the broker bearer; degrades
  /// to a read-only panel if `mint.token` is absent (an older broker).
  Future<void> _initDockingApi(String bearer) async {
    if (widget.role != Role.controller) return;
    final mint = await BrokerAuth.readMintToken();
    if (mint == null || !mounted) return;
    setState(() {
      _dockingApi = BrokerDockingApi(
        baseUrl: _brokerBaseUrl,
        mintToken: mint,
        bearerToken: bearer,
      );
    });
  }

  Future<void> _bootstrap() async {
    final token = await BrokerAuth.readToken();
    if (token == null) {
      _terminal.write(
          '[term] broker token not found; cannot register. Start ./broker/startup.sh\r\n');
      return;
    }
    final broker = BrokerClient(
      baseUrl: _brokerBaseUrl,
      token: token,
      label: widget.label,
      cwd: widget.cwd,
      role: widget.role,
      cols: _cols,
      rows: _rows,
      // C2b: register as headless so the broker renders read_screen as a
      // transcript (not a pty screen) for this worker.
      headless: widget.role == Role.worker && _headlessEnabled(),
    );
    final ok = await broker.register();
    if (!ok || !mounted) {
      _terminal.write('[term] broker registration failed\r\n');
      return;
    }
    setState(() {
      _broker = broker;
      _paneId = broker.paneId;
      _connState = broker.currentState;
    });
    _busModel.setSelfPaneId(broker.paneId);
    _initDockingApi(token);
    _busModel.setLink(broker.currentState);
    // B5: report this worker's window visibility NOW. register() opens the WS
    // and emits its first `connected` event before the state listener below is
    // attached (a broadcast stream drops it), so the on-connect re-assert never
    // runs for the FIRST connection — and the launch-hide report fired from the
    // first frame is dropped whenever registration hadn't finished yet. That left
    // hidden workers listed as visible in the roster, intermittently. The WS sink
    // buffers this until the socket is open.
    if (widget.role == Role.worker) {
      broker.reportVisibility(_windowVisible);
    }
    // Controller: poll the slot table so the sidebar shows empty slots greyed
    // (a low-frequency Timer, not a repaint-driving AnimationController — per the
    // NOSTROMO-LINK render-leak rule).
    if (widget.role == Role.controller) {
      Future<void> pollSlots() async {
        final s = await _broker?.listSlots();
        if (s != null && mounted) _busModel.setSlots(s);
      }

      pollSlots();
      _slotPollTimer = Timer.periodic(
          const Duration(seconds: 4), (_) => pollSlots());
    }
    _stateSub = broker.state.listen((s) {
      if (!mounted) return;
      setState(() => _connState = s);
      _busModel.setSelfPaneId(_broker?.paneId);
      _busModel.setLink(s);
      final connected = s == BrokerConnectionState.connected ||
          s == BrokerConnectionState.reconnected;
      // Re-assert ready on every connect: if we already saw a stable prompt
      // locally but the broker just restarted (or we re-registered with a
      // new pane_id), the broker's ready flag is back to false. markReady
      // is idempotent on the broker side, so just re-send.
      if (connected && _ready.isReady) {
        _broker?.markReady();
      }
      // Headless workers have NO pty ReadyDetector, so `_ready.isReady` is always
      // false for them — re-assert readiness here instead. On a broker RESTART the
      // broker's event ring is empty (it isn't replayed), so a surviving idle
      // worker would read as ready=false + state=starting and /tick would leave it
      // alone forever (the "stuck after restart" bug). Re-emit markReady, and on a
      // genuine reconnect regenerate the transcript with the free ($0),
      // read-only [kHeadlessInitTurn] (`/effort current` — it reads the effort,
      // never sets or persists it) so the worker recovers to ready+idle. Sent
      // whatever effort level is configured, including none.
      if (connected && _headless != null && _headlessReady) {
        _broker?.markReady();
        if (s == BrokerConnectionState.reconnected) {
          _headless!.sendTurn(kHeadlessInitTurn);
          _transcript?.noteTurnSent(kHeadlessInitTurn);
        }
      }
      // Sync initial paused state to the broker. Controllers default to
      // paused=true (loop stopped); this keeps the broker's pane.paused
      // mirror consistent. setPausedLocal is idempotent.
      if (connected && _paused) {
        _broker?.setPausedLocal(true);
      }
      // B5: re-assert this worker's window visibility on every (re)connect so
      // the broker roster stays correct across broker restarts (a hidden worker
      // spawned before the WS was up would otherwise read as visible).
      if (connected && widget.role == Role.worker) {
        _broker?.reportVisibility(_windowVisible);
      }
    });
    _inboundSub = broker.inbound.listen(
      _onBrokerInbound,
      // Don't let a thrown handler kill the subscription silently. Without
      // this, an unhandled exception during pty.write would cancel the
      // inbound listener while the WS stays connected — broker keeps logging
      // successful sends and nothing ever reaches the pty. See diagnosis in
      // broker/src/registry.rs::try_send.
      onError: (Object e, StackTrace st) {
        // ignore: avoid_print
        print('[term] inbound stream error (continuing): $e\n$st');
        _terminal.write('\r\n[term] inbound stream error: $e\r\n');
      },
      cancelOnError: false,
    );
    setWindowTitle(_titleString());
    // Model A: a worker runs headless by default (opt out with
    // OBSERVER_TERM_HEADLESS=0); the controller is always an interactive pty.
    if (widget.role == Role.worker && _headlessEnabled()) {
      _startHeadless(token);
    } else {
      _startPty(token);
    }
  }

  /// C2b/C3: run this worker headless (stream-json) — the term owns the `claude`
  /// process via HeadlessWorker, ships its NDJSON to the broker (which parses it
  /// for read_screen), and renders it in the hybrid TranscriptView (C3), driving
  /// turns from broker Input.
  Future<void> _startHeadless(String brokerToken) async {
    final paneId = _paneId ?? 'unset';
    // C3: create the transcript model first so the window shows TranscriptView
    // (STARTING / "awaiting first turn") immediately.
    final model = TranscriptModel();
    if (mounted) setState(() => _transcript = model);
    // EFFORT — launched with `--effort <level>` (the XO's level seeded at spawn,
    // else OBSERVER_TERM_EFFORT, default high — see _spawnEffort), then kept in
    // step with the XO by SetEffortCmd. null = pass no flag (session/account
    // default), shown as "default" in the transcript header until the opening
    // `/effort current` reply reports the real level.
    final effortLevel = _spawnEffort();
    // C3 header identity — the controller's status-line fields the term knows:
    // login@host · folder · effort (branch resolved async below).
    model.setHeaderInfo(
      login: Platform.environment['USER'] ??
          Platform.environment['LOGNAME'] ??
          '',
      host: Platform.localHostname,
      folder: cwdLabel(widget.cwd),
      effort: effortLevel ?? 'default',
    );
    unawaited(_refreshWorkerBranch(model));
    // Marker: harness (broker-token prefix) + worker (paneId). Unique, and lets
    // the reaper backstop (W2) identify THIS harness's own workers via
    // /proc/<pid>/environ — never a box-wide pattern sweep.
    final tokPrefix =
        brokerToken.substring(0, brokerToken.length < 8 ? brokerToken.length : 8);
    // Phase C: inherit the controller's model at spawn (seeded via widget.model
    // as a display like "Opus 4.8"). Resolve display → arg; null → '' = account
    // default (a wrong id would fail spawn, so "unknown" stays safe).
    final inheritedModel =
        widget.model.isEmpty ? '' : (resolveModelArg(widget.model) ?? '');
    final hw = HeadlessWorker(
      cwd: widget.cwd,
      marker: 'nostromo:$tokPrefix:$paneId',
      partial: _windowVisible, // D2: token-streaming only for the visible worker
      effort: effortLevel ?? '', // '' → no --effort flag
      model: inheritedModel,
      harnessRoot: _harnessRootForCrew(),
    );
    _headless = hw;
    final ok = await hw.start(
      env: buildEnvAllowlist(
        paneId: paneId,
        isController: false,
        brokerToken: brokerToken,
        brokerBaseUrl: _brokerBaseUrl,
      ),
    );
    if (!ok || !mounted) {
      return; // TranscriptView shows the empty/STARTING state
    }
    // Ship raw NDJSON lines to the broker (it parses them for read_screen).
    _headlessRawSub = hw.rawLines.listen((b) => _broker?.shipOutput(b));
    // Feed the hybrid transcript render (C3); refresh the branch each turn end.
    _headlessEventSub = hw.events.listen((e) {
      model.ingest(e);
      if (e is HeadlessResult) unawaited(_refreshWorkerBranch(model));
    });
    // Opening turn: the free ($0), read-only [kHeadlessInitTurn]
    // (`/effort current`). It does NOT set the effort (the --effort launch flag
    // already did) — it exists because a stream-json `claude` emits
    // `system/init` only AFTER its first stdin turn (term/tool/
    // headless_kill_probe.dart). With no turn, the NDJSON ring stays empty, the
    // broker reports headless_state=starting, and /tick leaves a `starting` pane
    // alone — so a freshly spawned worker would never get its first briefing
    // (the same stuck-at-starting class the reconnect handler above recovers
    // from). A slash command is CLI-layer, so it triggers init and settles the
    // worker at idle without a model turn. Sent before markReady so it is first
    // in claude's stdin FIFO, ahead of any broker-driven turn — and ALWAYS, so a
    // worker with no effort level configured still starts.
    hw.sendTurn(kHeadlessInitTurn);
    _transcript?.noteTurnSent(kHeadlessInitTurn);
    // A headless worker can accept a turn immediately; mark ready so /tick drives
    // it. (Turn/idle state is refined in C-T.)
    _headlessReady = true;
    _broker?.markReady();
  }

  /// C3: resolve the worker cwd's current git branch for the transcript header.
  Future<void> _refreshWorkerBranch(TranscriptModel model) async {
    try {
      final r = await Process.run(
          'git', ['-C', widget.cwd, 'rev-parse', '--abbrev-ref', 'HEAD']);
      final b = (r.stdout as String).trim();
      if (mounted && b.isNotEmpty) model.setHeaderInfo(branch: b);
    } catch (_) {/* not a git repo / git absent — leave branch blank */}
  }

  void _startPty(String brokerToken) {
    final paneId = _paneId ?? 'unset';
    try {
      final effortLevel = _spawnEffort();
      // Phase C: a broker-spawned WORKER inherits the controller's model at spawn
      // (widget.model, e.g. "Opus 4.8"), same as the headless path. Only added
      // for a resolvable display; empty/unresolvable → no --model = account
      // default (never a bad-id spawn). The controller / hand-launched panes have
      // an empty widget.model, so this is worker-only in practice.
      final inheritedModel =
          widget.model.isEmpty ? null : resolveModelArg(widget.model);
      _pty = Pty.start(
        'claude',
        // Both workers and the controller spawn in bypass-permissions mode
        // so the orchestrator's /tick loop never stalls on a permission prompt.
        // Effort is set ONLY here, by the launch flag: `--effort <level>` (the
        // OBSERVER_TERM_EFFORT level, default high) from the first token, with
        // no session-mode effort injected afterwards. No level configured → no
        // flag (session/account default).
        arguments: ptyClaudeArgs(
          effort: effortLevel,
          model: inheritedModel,
          harnessRoot:
              widget.role == Role.controller ? null : _harnessRootForCrew(),
          env: Platform.environment,
        ),
        workingDirectory: widget.cwd,
        environment: buildEnvAllowlist(
          paneId: paneId,
          isController: widget.role == Role.controller,
          brokerToken: brokerToken,
          brokerBaseUrl: _brokerBaseUrl,
        ),
        rows: _rows,
        columns: _cols,
      );
    } catch (e) {
      _terminal.write('[term] failed to spawn claude: $e\r\n');
      _terminal.write(
        '[term] PATH=${Platform.environment['PATH']}\r\n'
        '[term] try: which claude\r\n',
      );
      return;
    }

    // Stateful UTF-8 decoder. `pty.output` arrives as `Stream<Uint8List>`
    // with no guarantee that a multi-byte UTF-8 sequence (em-dash `—` = 3
    // bytes E2 80 94, box-drawing chars, etc.) lands within a single chunk.
    // A per-chunk `utf8.decode(...)` corrupts split sequences into
    // replacement characters (the `???` smear in the term display).
    // `Utf8Decoder.startChunkedConversion` returns a sink that buffers
    // incomplete trailing bytes between chunks; we pair it with a
    // per-add Sink<String> so each decoded fragment reaches the terminal
    // immediately. (Dart's stdlib `StringConversionSink.withCallback`
    // accumulates and only fires on close — wrong for a live stream.)
    _utf8ByteSink = const Utf8Decoder(allowMalformed: true)
        .startChunkedConversion(_PerAddStringSink((decoded) {
      // Accumulate into the write buffer; flush at most once per frame so
      // heavy output doesn't lock the UI thread. SGR-1 (bold) strip runs
      // on the accumulated batch at flush time, not per chunk. Cap the
      // buffer at _writeFlushThresholdBytes — when claude streams a huge
      // burst (session resume can dump megabytes in one go), we don't
      // want to grow _pendingWrite unbounded and then synchronously
      // write the whole thing.
      _ready.observe(decoded);
      // Watch the CONTROLLER pane for an unrecoverable context-overflow error
      // ("Prompt too long"); auto-recover with /clear + a re-orientation prompt.
      _watchControllerFatalError(decoded);
      // Frozen for reading: buffer output (bounded) instead of writing it to the
      // terminal, so the scrollback doesn't trim/shift under the user. The broker
      // still gets the raw bytes via _outputSub, so it stays current.
      if (_held) {
        _heldBuffer.write(decoded);
        if (_heldBuffer.length > _heldBufferCap) {
          final s = _heldBuffer.toString();
          _heldBuffer
            ..clear()
            ..write(s.substring(s.length - _heldBufferCap));
        }
        return;
      }
      _pendingWrite.write(decoded);
      if (_pendingWrite.length >= _writeFlushThresholdBytes) {
        _writeFlushTimer?.cancel();
        _writeFlushTimer = null;
        _flushPendingWrite();
      } else {
        _writeFlushTimer ??= Timer(_nextFlushDelay(), _flushPendingWrite);
      }
      _scheduleShipScreen();
    }));
    _outputSub = _pty!.output.listen((bytes) {
      // Broker gets the original byte stream untouched (only re-chunked).
      _queueShipOutput(bytes);
      // Terminal gets bytes through the stateful decoder.
      _utf8ByteSink!.add(bytes);
    }, onDone: () {
      _flushShipOutput();
      _utf8ByteSink?.close();
    });

    // LOCAL keystrokes — fan out to pty AND mark user-active on the broker.
    _terminal.onOutput = (data) {
      _pty?.write(Uint8List.fromList(utf8.encode(data)));
      _broker?.shipUserInputMarker();
      _captureLocalPrompt(data);
    };

    _terminal.onResize = (w, h, _, _) {
      _cols = w;
      _rows = h;
      _pty?.resize(h, w);
      _broker?.shipResize(w, h);
    };
    if (Platform.isLinux && mounted) {
      _termCols = -1;
      setState(() {});
    }

    _terminal.onTitleChange = (t) {
      setWindowTitle(_titleString(oscTitle: t));
      // NOTE: deliberately NOT fed to the activity banner — the OSC title ticks
      // every second (spinner/elapsed-time) and would re-animate the banner
      // constantly. The banner is prompt-driven instead (see _updateDirective).
    };

    _pty!.exitCode.then((code) {
      if (!mounted) return;
      _terminal.write('\r\n[term] claude exited with code $code\r\n');
    });
  }

  // Screen snapshots for the broker: a trailing debounce (ship 100 ms after
  // output goes quiet) with a 1 s MAX WAIT. The old per-chunk cancel+re-arm had
  // no max wait, so continuous streaming shipped nothing until output paused
  // (a stale read_screen), and re-created a Timer per 1 KB chunk. Serializing
  // 200 lines is the expensive part, so while output streams it happens at
  // most once a second; a snapshot identical to the last one shipped is
  // skipped (claude's idle redraws often repaint the same text). The 8 s
  // heartbeat keeps the broker's liveness watchdog fed regardless.
  static const int _screenQuietMs = 100;
  static const int _screenMaxWaitMs = 1000;
  int _screenLastOutputMs = 0;
  int _screenPendingSinceMs = 0;
  String? _lastShippedScreen;
  int _lastShippedCols = -1;
  int _lastShippedRows = -1;

  void _scheduleShipScreen() {
    final now = DateTime.now().millisecondsSinceEpoch;
    _screenLastOutputMs = now;
    if (_screenDebounce != null) return; // a check is already pending
    _screenPendingSinceMs = now;
    _screenDebounce = Timer(
        const Duration(milliseconds: _screenQuietMs), _screenDebounceFired);
  }

  void _screenDebounceFired() {
    final now = DateTime.now().millisecondsSinceEpoch;
    final quietFor = now - _screenLastOutputMs;
    if (quietFor < _screenQuietMs &&
        now - _screenPendingSinceMs < _screenMaxWaitMs) {
      // Output is still arriving and the max wait hasn't elapsed: check again
      // when the quiet window would end (one timer per ~100 ms, not per chunk).
      _screenDebounce = Timer(
          Duration(milliseconds: _screenQuietMs - quietFor),
          _screenDebounceFired);
      return;
    }
    _screenDebounce = null;
    _shipScreenNow();
    if (quietFor < _screenQuietMs) {
      // Shipped on the max wait mid-stream — keep watching for the next one.
      _screenPendingSinceMs = now;
      _screenDebounce = Timer(
          const Duration(milliseconds: _screenQuietMs), _screenDebounceFired);
    }
  }

  void _shipScreenNow() {
    if (!mounted || _broker == null) return;
    try {
      // Ship the viewport PLUS preceding scrollback (up to _kShipScreenLines),
      // not just the on-screen rows: the terminal is pane-sized again (~30-50
      // rows), so a viewport-only snapshot would starve the MCP `read_screen`
      // scraper. With `tui: default` xterm.dart keeps real scrollback, so this
      // gives the controller genuine history. cols/rows stay the live viewport
      // dimensions.
      final text = serializeRecent(_terminal, maxLines: _kShipScreenLines);
      final cols = _terminal.viewWidth;
      final rows = _terminal.viewHeight;
      if (text != _lastShippedScreen ||
          cols != _lastShippedCols ||
          rows != _lastShippedRows) {
        _broker!.shipScreen(text, cols, rows);
        _lastShippedScreen = text;
        _lastShippedCols = cols;
        _lastShippedRows = rows;
      }
    } catch (_) {}
  }

  /// Drain the accumulated decoded string into xterm.dart in one or more
  /// sub-writes, then keep the scroll position stuck to the bottom unless
  /// the user has scrolled up to read history.
  ///
  /// For batches up to _maxSyncWriteBytes we write synchronously. For
  /// larger batches (session resume can hand us megabytes in one go) we
  /// split into ~8 KB chunks and yield to the event loop between each
  /// so the UI thread doesn't block long enough for macOS to kill us.
  void _flushPendingWrite() {
    _writeFlushTimer = null;
    if (_pendingWrite.isEmpty) return;
    _lastFlushMs = DateTime.now().millisecondsSinceEpoch;
    if (_flushing) {
      // Re-entrant call (caller fired the threshold path and cancelled the
      // pending timer, or the timer fired while we were inside an async
      // flush). Schedule a retry timer — the in-flight async flush also
      // checks _pendingWrite when it completes, but we belt-and-braces
      // here so a stalled async write can never strand the buffer.
      _writeFlushTimer ??= Timer(_writeFlushInterval, _flushPendingWrite);
      return;
    }
    // Sanitize two xterm.dart 4.0.0 parser bugs before writing (see
    // ansi_sanitize.dart): a mis-parsed `ESC[>4;2m` that stuck underline ON for
    // every cell, and SGR-22 failing to clear bold (so bold bled everywhere).
    // Genuine `ESC[1m`…`ESC[22m` emphasis still renders bold, now scoped
    // correctly. _ansiCarry holds a CSI that split across flushes.
    final (batch, carry) =
        sanitizeXtermAnsi(_ansiCarry + _pendingWrite.toString());
    _pendingWrite.clear();
    _ansiCarry = carry;
    if (batch.isEmpty) return;
    if (batch.length <= _maxSyncWriteBytes) {
      try {
        _terminal.write(batch);
      } catch (e) {
        // ignore: avoid_print
        print('[term] terminal.write failed: $e');
      }
      // No manual scroll-to-bottom — xterm.dart's RenderTerminal has its
      // own native _stickToBottom logic that does this correctly and
      // disengages the moment the user scrolls up by 1px.
      return;
    }
    _writeAsyncInChunks(batch);
  }

  Future<void> _writeAsyncInChunks(String text) async {
    _flushing = true;
    try {
      for (var i = 0; i < text.length; i += _maxSyncWriteBytes) {
        if (!mounted) return;
        final end = (i + _maxSyncWriteBytes < text.length)
            ? i + _maxSyncWriteBytes
            : text.length;
        try {
          _terminal.write(text.substring(i, end));
        } catch (e) {
          // ignore: avoid_print
          print('[term] terminal.write chunk failed: $e');
        }
        // Yield to the event loop so we don't block the UI thread for the
        // full duration of a multi-MB session-resume replay.
        await Future<void>.delayed(Duration.zero);
      }
    } finally {
      _flushing = false;
    }
    if (!mounted) return;
    // No manual scroll-to-bottom — xterm.dart's RenderTerminal handles it
    // natively (and yields to user scroll-up correctly). See the sync-path
    // comment in _flushPendingWrite for the full reasoning.
    // Drain any bytes that arrived during this async flush — caller might
    // have hit the threshold and bounced off the _flushing guard.
    if (_pendingWrite.isNotEmpty) {
      _flushPendingWrite();
    }
  }

  void _onReady() {
    _broker?.markReady();
    // The ready-time injects are the controller-only `/tui default` (see
    // _maybeInjectTuiDefault) and, when operator policy orders are pending,
    // `/harness-news` (_maybeInjectHarnessNews). Effort is NOT injected here: it is set by the
    // `--effort <level>` launch flag in _startPty, so there is no session-mode
    // effort to (re)apply and nothing to order after the renderer switch.
    _maybeInjectTuiDefault();
    _maybeInjectHarnessNews();
  }

  // ---- `/harness-news` inject (CONTROLLER only) ---------------------------
  bool _newsChecked = false;

  /// Once per launch, on the CONTROLLER only: when this instance has operator
  /// policy orders it has not applied (`bin/nostromo-harness-news.py pending
  /// --count` > 0), type `/harness-news` so the XO applies them. Nothing is
  /// typed when none are pending, the script is missing or fails, or
  /// `OBSERVER_TERM_HARNESS_NEWS=0`. Typed after the `/tui default` inject has
  /// settled, text then a separate Enter (slash-command autocomplete can
  /// swallow a glued CR). The authority is the merged news entry, not this
  /// keystroke: /harness-news re-checks it is the XO and reads the entries.
  Future<void> _maybeInjectHarnessNews() async {
    if (_newsChecked ||
        widget.role != Role.controller ||
        !harnessNewsEnabled(Platform.environment)) {
      return;
    }
    _newsChecked = true;
    final root = _controllerCwd();
    final script = '$root/bin/nostromo-harness-news.py';
    if (!File(script).existsSync()) return;
    int pending;
    try {
      final r = await Process.run('python3', [script, 'pending', '--count'],
              workingDirectory: root)
          .timeout(const Duration(seconds: 20));
      pending = r.exitCode == 0 ? parsePendingCount('${r.stdout}') : 0;
    } catch (_) {
      return;
    }
    if (pending <= 0) return;
    await Future.delayed(const Duration(seconds: 6));
    if (!mounted || _pty == null) return;
    _pty!.write(Uint8List.fromList(utf8.encode(kHarnessNewsCommand)));
    Future.delayed(const Duration(milliseconds: 150), () {
      if (!mounted || _pty == null) return;
      _pty!.write(Uint8List.fromList(utf8.encode('\r')));
    });
  }

  // ---- `/tui default` renderer inject (CONTROLLER only) -------------------
  bool _tuiInjected = false;

  /// Whether the controller runs `/tui default` on startup to set the terminal
  /// renderer to the default. On by default; set `OBSERVER_TERM_TUI_DEFAULT=0`
  /// (in repo-root `.env`) to disable.
  bool _tuiDefaultEnabled() {
    final v =
        Platform.environment['OBSERVER_TERM_TUI_DEFAULT']?.trim().toLowerCase();
    if (v == null) return true;
    return !(v == '0' || v == 'false' || v == 'off' || v == 'no' || v.isEmpty);
  }

  /// Run `/tui default` ONCE, on the CONTROLLER only. The renderer is also
  /// pinned to `default` persistently in settings.json (term/startup.sh's
  /// ensure_tui_default), but the controller re-asserts it live as
  /// belt-and-braces because the `fullscreen` renderer breaks mouse-wheel
  /// scrolling / text selection in the Flutter term (root-caused: the
  /// scroll-wheel bug is fullscreen-only; `default` resolves it). Typed the same
  /// way an operator would (text, then a separate Enter so slash-command
  /// autocomplete can't swallow the submitting CR). When settings.json already
  /// holds `default` — the normal case, since startup.sh guarantees the key —
  /// `/tui default` is a harmless no-op confirm with no session restart. The
  /// ReadyDetector is one-shot (`_onReady` fires once), and [_tuiInjected]
  /// guards against a second call regardless.
  void _maybeInjectTuiDefault() {
    if (_tuiInjected ||
        widget.role != Role.controller ||
        !_tuiDefaultEnabled()) {
      return;
    }
    _tuiInjected = true;
    Future.delayed(const Duration(milliseconds: 600), () {
      if (!mounted || _pty == null) return;
      _pty!.write(Uint8List.fromList(utf8.encode('/tui default')));
      Future.delayed(const Duration(milliseconds: 150), () {
        if (!mounted || _pty == null) return;
        _pty!.write(Uint8List.fromList(utf8.encode('\r')));
      });
    });
  }

  // ---- controller fatal-context-error watchdog ----------------------------
  // The orchestrator can't recover its own overflowed context — a "Prompt too
  // long" / context-overflow error is terminal for the conversation. The term,
  // as an external observer, detects it and drives the recovery: /clear, then a
  // kickstarter prompt that re-orients the freshly-cleared controller from disk.
  final StringBuffer _fatalTail = StringBuffer();
  bool _fatalRecovering = false;

  /// See [isFatalContextError] (lib/src/fatal_context.dart): it excludes login
  /// failures, which /clear cannot fix (panele159:K2).
  bool _isFatalContextError(String s) => isFatalContextError(s);

  // Cheap pre-filter for the watcher: the full check needs a "too long" phrase
  // somewhere in the 4 KB tail, so only run it while one was seen in the last
  // 4 KB of output. Before, every 1 KB pty chunk copied the 4 KB tail,
  // lower-cased it and scanned it up to six times.
  static final RegExp _tooLongRe = RegExp(
      r'prompt is too long|prompt too long|input is too long',
      caseSensitive: false);
  String _fatalOverlap = '';
  int _charsSinceTooLong = 1 << 30;

  void _watchControllerFatalError(String decoded) {
    // Controller only (the kickstarter is orchestrator-specific), and never
    // re-enter while a recovery is already in flight / cooling down.
    if (widget.role != Role.controller || _fatalRecovering) return;
    _fatalTail.write(decoded);
    // Trim lazily (at 2× the window) so the copy happens once per ~4 KB of
    // output rather than on every chunk.
    if (_fatalTail.length > 8192) {
      final s = _fatalTail.toString();
      _fatalTail
        ..clear()
        ..write(s.substring(s.length - 4096));
    }
    // Scan only the new chunk plus a short overlap (a phrase split across two
    // chunks still matches).
    final probe = _fatalOverlap + decoded;
    _fatalOverlap =
        probe.length > 32 ? probe.substring(probe.length - 32) : probe;
    if (_tooLongRe.hasMatch(probe)) {
      _charsSinceTooLong = 0;
    } else {
      _charsSinceTooLong += decoded.length;
    }
    if (_charsSinceTooLong > 4096) return;
    final tail = _fatalTail.toString();
    if (!_isFatalContextError(
        tail.length > 4096 ? tail.substring(tail.length - 4096) : tail)) {
      return;
    }
    _fatalRecovering = true;
    _fatalTail.clear();
    _fatalOverlap = '';
    _charsSinceTooLong = 1 << 30;
    _terminal.write(
        '\r\n[term] PRIORITY ONE: context-overflow error detected — '
        'auto-recovering (/clear + re-orient)…\r\n');
    // Let the error finish painting, then drive the recovery sequence.
    Future.delayed(const Duration(seconds: 2), _recoverFromFatalContext);
  }

  /// Recovery: /clear (drop the dead context) → kickstarter re-orientation
  /// prompt. Each command's submitting Enter is a separate keystroke
  /// (slash-command autocomplete can swallow a glued CR). Effort is NOT
  /// re-asserted: `/clear` keeps the launch `--effort` level (verified live on
  /// claude 2.1.280), and an interactive `/effort <level>` would also save that
  /// level as the login's default in ~/.nostromo-review-agent/settings.json.
  void _recoverFromFatalContext() {
    if (!mounted || _pty == null) {
      _fatalRecovering = false;
      return;
    }
    void send(String text) =>
        _pty!.write(Uint8List.fromList(utf8.encode(text)));
    void enter() => send('\r');

    // 1. /clear — wipe the overflowed conversation.
    send('/clear');
    Future.delayed(const Duration(milliseconds: 200), () {
      if (!mounted || _pty == null) return;
      enter();
      // 2. Kickstarter: once /clear has settled, re-orient the freshly-cleared
      //    controller from disk.
      Future.delayed(const Duration(seconds: 5), () {
        if (!mounted || _pty == null) return;
        send(_kickstarterPrompt());
        Future.delayed(const Duration(milliseconds: 200), () {
          if (!mounted || _pty == null) return;
          enter();
          // Cooldown before the watchdog can fire again (also long enough
          // for the kickstarter's own echo to leave the 4 KB scan tail).
          Future.delayed(const Duration(minutes: 2),
              () => _fatalRecovering = false);
        });
      });
    });
  }

  /// Single-line (no embedded newlines — Claude Code treats `\n` as multi-line,
  /// not submit) re-orientation prompt for a controller whose context was just
  /// cleared. Drives it to rebuild situational awareness from disk + the broker
  /// before acting, then resume the orchestration loops.
  String _kickstarterPrompt() {
    return '[recovery] Your conversation context was just auto-cleared by the '
        'term after an unrecoverable context-overflow error (the context window '
        'filled and could not be compacted). You are NOSTROMO, the orchestrator '
        'for this repo, and you have LOST all in-conversation memory of what you '
        'were doing — the files on disk are now your only source of truth. '
        'Before taking ANY orchestration action, rebuild situational awareness: '
        '(1) read CLAUDE.md (an index of your operating doctrine) and load the '
        'skills it names when a situation calls for them, starting with pane-ops; '
        '(2) read MASTER_PLAN.md and ORCHESTRATOR_STATUS.md; '
        '(3) read the most recent files under reports/orchestrator/ '
        '(orchestrator-*.jsonl, super-tick-*.md, coordination-hints.json, '
        'pane-state.json) to recover recent decisions and per-pane state; '
        '(4) inspect every worker pane via the broker MCP tools (list_panes, '
        'get_pane_status, read_screen) to see what each worker is doing right '
        'now; (5) reconcile what you find, update ORCHESTRATOR_STATUS.md, then '
        'resume management: run CronList, then start only the loops that are '
        'missing (/nostromo-standup starts all three; singly, /orchestrate starts '
        '/loop 15m /tick, /super-orchestrate starts /loop 1h /super-tick, and the '
        'watchdog is /loop 1h /nostromo-watchdog). Never run two /tick loops. '
        'Do not skip the disk read — your in-memory plan is gone.';
  }

  /// Intercept key events BEFORE xterm.dart's keytab / shortcut handlers.
  /// `TerminalView.onKeyEvent` is consulted first in `_handleKeyEvent`, so
  /// returning [KeyEventResult.handled] short-circuits the default pipeline;
  /// returning [KeyEventResult.ignored] lets the default keytab / shortcut
  /// handlers run unchanged.
  ///
  /// Handles:
  ///  - Option(Alt)+Enter / Shift+Enter → insert a line feed in Claude's input
  ///    box (ESC+CR for Alt, LF for Shift). Plain Enter is NOT intercepted, so
  ///    it still submits via the default keytab (`\r`).
  ///  - Cmd+C with an active selection → copy with space-compensation so empty
  ///    / styled-blank cells (cp==0) emit a literal space and word boundaries
  ///    survive. (xterm's default copy collapses these, running words together.)
  KeyEventResult _handleTerminalKeyEvent(FocusNode focusNode, KeyEvent event) {
    if (event is! KeyDownEvent && event is! KeyRepeatEvent) {
      return KeyEventResult.ignored;
    }
    // The operator is typing: repaint at the interactive rate for a moment so
    // echo and the redraws it triggers stay snappy (TermFlushPolicy).
    _lastUserInputMs = DateTime.now().millisecondsSinceEpoch;
    final kb = HardwareKeyboard.instance;
    final isAlt = kb.isAltPressed;
    final isShift = kb.isShiftPressed;
    final isCtrl = kb.isControlPressed;
    final isMeta = kb.isMetaPressed;

    // ---- line feed: Option+Enter (ESC+CR) / Shift+Enter (LF) ----------------
    if (event.logicalKey == LogicalKeyboardKey.enter) {
      if (isAlt && !isCtrl && !isShift && !isMeta) {
        // Option(Alt)+Enter → ESC then CR so Claude's input inserts a newline.
        if (_pty != null) {
          _pty!.write(Uint8List.fromList(utf8.encode('\x1b\r')));
          _broker?.shipUserInputMarker();
          return KeyEventResult.handled;
        }
      }
      if (isShift && !isCtrl && !isAlt && !isMeta) {
        // Shift+Enter → LF newline.
        if (_pty != null) {
          _pty!.write(Uint8List.fromList(utf8.encode('\n')));
          _broker?.shipUserInputMarker();
          return KeyEventResult.handled;
        }
      }
      // Plain Enter (or other combos) → let the default handler submit `\r`.
      return KeyEventResult.ignored;
    }

    // ---- copy with space compensation: ⌘C (macOS) / Ctrl+Shift+C (Linux) ----
    // On Linux this MUST require Shift: bare Ctrl+C has to stay SIGINT so it
    // still reaches `claude` (and so the orchestrator's send_control(C-c) hang
    // recovery keeps working). See src/shortcuts.dart.
    if (event.logicalKey == LogicalKeyboardKey.keyC &&
        isAppModifierPressed(kb)) {
      final selection = _termCtrl.selection;
      if (selection == null) {
        return KeyEventResult.ignored; // nothing selected — let default run
      }
      final text = _buildClipboardTextFromSelection(_terminal, selection);
      // Fire-and-forget; clipboard write is async but the key is handled now.
      Clipboard.setData(ClipboardData(text: text));
      return KeyEventResult.handled;
    }

    // ---- hold / freeze output: ⌘S (macOS) / Ctrl+Shift+S (Linux) ------------
    // Handled HERE, at the terminal's own onKeyEvent seam, exactly like the copy
    // shortcut above — NOT only via the outer app-level Shortcuts widget
    // (appShortcut(keyS) → _ToggleHoldIntent). When the TerminalView holds focus
    // — i.e. whenever the operator can type into the pane — a bare Ctrl+Shift+S
    // did not reliably reach that outer Shortcuts on the Linux fleet, so the hold
    // toggle silently never fired in crew panes (operator-reported). This seam is
    // the FIRST thing xterm consults for any key it is about to process
    // (_handleKeyEvent → widget.onKeyEvent, before terminal.keyInput), so every
    // key that reaches the pty provably passes through here first — making the
    // toggle as reliable as typing itself. Toggle on KeyDown only so a held combo
    // can't flap it (mirrors the outer SingleActivator's includeRepeats:false).
    // The outer Shortcuts wiring is kept as a fallback for when focus is NOT on
    // the terminal (e.g. before the first click).
    if (event is KeyDownEvent &&
        event.logicalKey == LogicalKeyboardKey.keyS &&
        isAppModifierPressed(kb)) {
      _toggleHold();
      return KeyEventResult.handled;
    }

    // ---- image paste: clipboard image → temp PNG → inject its path ----------
    // xterm.dart's paste is text-only (it reads Clipboard.kTextPlain), so an
    // IMAGE on the clipboard pastes nothing. Claude Code attaches a pasted /
    // typed file path (identical to a Finder drag-drop), so on the paste combo
    // we read the clipboard image ourselves, drop it to a temp PNG, and inject
    // that path into the pty. macOS convention for image paste is Ctrl+V; we
    // also accept ⌘V. When the clipboard holds NO image we return ignored so
    // normal TEXT paste (⌘V) or the pty's own literal Ctrl+V runs unchanged.
    if (event is KeyDownEvent &&
        event.logicalKey == LogicalKeyboardKey.keyV &&
        (isCtrl || isMeta) &&
        !isAlt &&
        _pty != null) {
      final imgPath = _extractClipboardImageToTempFile();
      if (imgPath != null) {
        // Inject the path (trailing space finalises the token) — do NOT submit,
        // mirroring drag-drop so the user can add text before Enter.
        _pty!.write(Uint8List.fromList(utf8.encode('$imgPath ')));
        _broker?.shipUserInputMarker();
        return KeyEventResult.handled;
      }
      // No image on the clipboard — let the default handler run (⌘V text paste
      // on macOS, or the pty's own Ctrl+V on Linux).
      return KeyEventResult.ignored;
    }

    return KeyEventResult.ignored;
  }

  /// Reads the selected buffer range and builds plain text with space
  /// compensation for empty cells. Mirrors `screen_serializer.dart`: a cell
  /// with codePoint==0 (empty or styled-blank) becomes a literal space so word
  /// boundaries survive (xterm's `getText` drops them, running words together).
  /// Continuation cells of wide chars (cp!=0, width==0) are skipped.
  String _buildClipboardTextFromSelection(
      Terminal terminal, BufferRange selection) {
    final buffer = terminal.buffer;
    final range = selection.normalized;
    final lines = <String>[];

    for (final segment in range.toSegments()) {
      if (segment.line < 0 || segment.line >= buffer.lines.length) {
        continue;
      }
      final line = buffer.lines[segment.line];
      final startCol = segment.start ?? 0;
      final endCol = segment.end ?? buffer.viewWidth;

      final sb = StringBuffer();
      for (var col = startCol; col < endCol; col++) {
        final codePoint = line.getCodePoint(col);
        final cellWidth = line.getWidth(col);
        // Skip continuation cells of wide chars (cp != 0, width == 0).
        if (codePoint != 0 && cellWidth == 0) {
          continue;
        }
        // Empty or styled-blank cell → emit a literal space (compensation).
        if (codePoint == 0) {
          sb.write(' ');
        } else {
          sb.writeCharCode(codePoint);
        }
      }
      // Trim trailing compensation spaces per line — terminals drop trailing
      // whitespace on copy, and this matches screen_serializer.dart. Without it
      // every copied line is padded with spaces out to the terminal width.
      lines.add(sb.toString().trimRight());
    }

    return lines.join('\n');
  }

  /// If the OS clipboard holds an image, write it to a temp PNG and return the
  /// absolute path; otherwise return null. Deliberately SYNCHRONOUS (runs a
  /// short `osascript` / `xclip` probe) so the key handler can decide
  /// handled-vs-ignored in the same turn — an async probe would let the default
  /// text-paste fire first and double-paste. macOS is fully supported; Linux is
  /// best-effort via xclip (X11) then wl-paste (Wayland). Any failure → null,
  /// so paste silently falls back to the normal text path.
  String? _extractClipboardImageToTempFile() {
    try {
      final path =
          '${Directory.systemTemp.path}/observer-paste-${DateTime.now().millisecondsSinceEpoch}.png';
      if (Platform.isMacOS) {
        // Coerce the pasteboard to PNG and write it; `on error` fires when the
        // clipboard has no image representation, leaving stdout != "OK".
        final r = Process.runSync('osascript', [
          '-e', 'try',
          '-e', 'set pngData to (the clipboard as «class PNGf»)',
          '-e',
          'set fh to open for access (POSIX file "$path") with write permission',
          '-e', 'set eof fh to 0',
          '-e', 'write pngData to fh',
          '-e', 'close access fh',
          '-e', 'return "OK"',
          '-e', 'on error',
          '-e', 'try',
          '-e', 'close access (POSIX file "$path")',
          '-e', 'end try',
          '-e', 'return "NOIMAGE"',
          '-e', 'end try',
        ]);
        if (r.stdout.toString().trim() == 'OK') {
          final f = File(path);
          if (f.existsSync() && f.lengthSync() > 0) return path;
        }
        return null;
      }
      if (Platform.isLinux) {
        // Raw bytes (stdoutEncoding: null) — a String decode corrupts the PNG.
        for (final probe in <List<String>>[
          ['xclip', '-selection', 'clipboard', '-t', 'image/png', '-o'],
          ['wl-paste', '--type', 'image/png'],
        ]) {
          try {
            final r = Process.runSync(probe.first, probe.sublist(1),
                stdoutEncoding: null);
            final out = r.stdout;
            if (r.exitCode == 0 && out is List<int> && out.isNotEmpty) {
              File(path).writeAsBytesSync(out);
              return path;
            }
          } catch (_) {
            // probe tool not installed — try the next one
          }
        }
        return null;
      }
      return null;
    } catch (_) {
      return null;
    }
  }

  /// Accumulate local keystrokes into a line; on Enter, treat the line as a new
  /// prompt and update the CURRENT DIRECTIVE banner. Best-effort: ESC sequences
  /// (arrow keys, paste brackets) abandon the in-progress line rather than
  /// polluting it. Injected prompts arrive via _onBrokerInbound, not here.
  void _captureLocalPrompt(String data) {
    for (final cu in data.codeUnits) {
      if (cu == 13 || cu == 10) {
        final line = _inputBuf.toString().trim();
        _inputBuf.clear();
        if (line.isNotEmpty) _updateDirective(line);
      } else if (cu == 127 || cu == 8) {
        final s = _inputBuf.toString();
        _inputBuf.clear();
        if (s.isNotEmpty) _inputBuf.write(s.substring(0, s.length - 1));
      } else if (cu == 27) {
        _inputBuf.clear(); // ESC: navigation/paste — not prompt text
        return;
      } else if (cu >= 32) {
        _inputBuf.writeCharCode(cu);
      }
    }
    if (_inputBuf.length > 2000) _inputBuf.clear(); // safety bound
  }

  /// Set the banner directive from a submitted prompt. Sanitizes + dedups so the
  /// banner only re-animates when the prompt actually changes.
  void _updateDirective(String raw) {
    var s = raw
        .replaceAll(RegExp(r'[\x00-\x1f\x7f]'), ' ')
        .replaceAll(RegExp(r'\s+'), ' ')
        .trim();
    if (s.length < 3 || s == _activity) return;
    if (mounted) setState(() => _activity = s);
  }

  void _onBrokerInbound(BrokerInbound msg) {
    // Every branch wrapped because flutter_pty's `write` can throw on a
    // broken slave fd (EBADF after pty death, EPIPE if the child collected
    // SIGPIPE, etc). Without the wrap, a throw escapes into the broadcast
    // stream subscription and we end up in the "broker sending, term not
    // receiving" state diagnosed during development.
    try {
      if (msg is GlobalBusFeedCmd) {
        // SIDEBAR-ONLY telemetry: feed the NOSTROMO-LINK rail. Never written to
        // the pty, never acked — the pane's Claude session must not see it.
        _busModel.ingestFeed(msg);
        return;
      }
      if (msg is UsageFeedCmd) {
        // SIDEBAR-ONLY telemetry: per-account Max usage for the controller's
        // ACCOUNTS panel. Never written to the pty, never acked.
        _busModel.ingestUsage(msg);
        return;
      }
      if (msg is QueryGeometryCmd) {
        // Window-layout "save": report this window's native geometry. Never
        // touches the pty — pure window telemetry.
        final reqId = msg.reqId;
        getWindowGeometry().then((g) => _broker?.sendGeometry(reqId, g));
        return;
      }
      if (msg is ApplyGeometryCmd) {
        // Window-layout "apply": snap this window to the saved frame. The
        // native side resolves the display and clamps on-screen; a missing
        // display degrades gracefully. Never touches the pty.
        applyWindowGeometry(msg.args);
        return;
      }
      if (msg is InputCmd) {
        // C2b: headless worker — a broker Input is a user TURN written to
        // claude's stdin (not pty keystrokes). press_enter is irrelevant.
        if (_headless != null) {
          _headless!.sendTurn(msg.text);
          _transcript?.noteTurnSent(msg.text); // C3: flip to WORKING + show the prompt
          _updateDirective(msg.text);
          return;
        }
        if (_pty == null) {
          // ignore: avoid_print
          print('[term] InputCmd received but _pty is null '
              '(len=${msg.text.length}); pane is connected to broker but pty is dead');
          _terminal.write(
              '\r\n[term] dropped broker input: pty is gone — restart this pane\r\n');
          return;
        }
        // Broker-injected — write to pty WITHOUT a user_input_marker.
        final payload = msg.pressEnter ? '${msg.text}\r' : msg.text;
        _pty!.write(Uint8List.fromList(utf8.encode(payload)));
        // An injected prompt (orchestrator send_input) IS a new directive.
        _updateDirective(msg.text);
      } else if (msg is ControlCmd) {
        // Headless: every key is a no-op. The broker turns C-c into a
        // HeadlessInterruptCmd (a stdin control request); a signal here would
        // kill `claude -p` (2026-11-05). enter/esc/C-d have no input buffer.
        if (_headless != null) return;
        _writeControl(msg.key);
      } else if (msg is HeadlessInterruptCmd) {
        _headless?.sendControlLine(msg.line);
      } else if (msg is PausedCmd) {
        if (!mounted) return;
        setState(() => _paused = msg.paused);
        setWindowTitle(_titleString());
      } else if (msg is NotifyCmd) {
        // v2 sidechannel; render as an inline banner row in the terminal.
        _terminal.write('\r\n[orchestrator] ${msg.text}\r\n');
      } else if (msg is BusEventCmd) {
        // Broker-native bus coordination event. Inject as a `[bus]`-prefixed
        // line so the receiving Claude session knows it's a coordination
        // message (not operator input), submitted like an InputCmd. Then ack
        // so the broker marks it delivered and stops re-queuing it.
        if (_pty == null) {
          // ignore: avoid_print
          print('[term] BusEventCmd received but _pty is null '
              '(id=${msg.id}); cannot inject — pane is being torn down');
          // Do NOT ack: we never injected it, so advancing the broker's
          // last_bus_ack_id would be a false positive. The event is preserved
          // in the broker's durable bus log (inspectable via read_bus); a
          // dead pty can't be revived from here anyway (operator restarts the
          // pane), so there's nothing more to do.
          return;
        }
        final line = '[bus] ${msg.from}/${msg.kind}: ${msg.payload}';
        _pty!.write(Uint8List.fromList(utf8.encode(line)));
        // Submit as a SEPARATE keystroke after a beat — mirrors the
        // controller `/tui default` inject (_maybeInjectTuiDefault) and the
        // orchestrator's send_input + send_control(enter) pairing. A CR glued
        // into the same write is unreliably treated as a submit by Claude
        // Code's input box (autocomplete / multiline-paste swallowing), which
        // left delivered bus lines parked unsubmitted ("BusAck ≠ consumed").
        // The broker also sends a belt-and-braces Control{enter} ~300 ms after
        // delivery; the duplicate Enter lands on an empty prompt and is a no-op.
        Future.delayed(const Duration(milliseconds: 150), () {
          if (!mounted || _pty == null) return;
          _pty!.write(Uint8List.fromList(utf8.encode('\r')));
        });
        _broker?.sendBusAck(msg.id);
        // Flash this pane's row in the sidebar log.
        _busModel.ingestOwnEvent(msg);
      } else if (msg is ResizeCmd) {
        _cols = msg.cols;
        _rows = msg.rows;
        _terminal.resize(msg.cols, msg.rows);
        _pty?.resize(msg.rows, msg.cols);
      } else if (msg is SpawnWorkerCmd) {
        // B3: this term is the resident launcher (the controller). Fork a new
        // detached worker window seeded to boot straight into the slot cwd —
        // hidden by default (B5) for the managed fleet.
        final role = roleFromWire(msg.role);
        spawnAnotherTerm(
            role: role,
            cwd: msg.cwd,
            label: msg.label,
            hidden: msg.hidden,
            model: msg.model,
            effort: msg.effort);
      } else if (msg is SetVisibleCmd) {
        // B5: hide/show this window on broker command (pty stays alive).
        _applyWindowVisible(msg.visible);
      } else if (msg is SetModelCmd) {
        // Phase C: the controller changed model → follow it. Resolve the display
        // to a /model arg; an unresolvable display is ignored (keep current
        // model) rather than guessed. (Effort follows via SetEffortCmd.)
        final arg = resolveModelArg(msg.model);
        if (arg == null || arg.isEmpty) return;
        if (_headless != null) {
          // Headless: a free `/model` stdin turn (proven $0, honored live).
          _headless!.setModel(arg);
          _transcript?.noteTurnSent('/model $arg');
          return;
        }
        if (_pty != null) {
          // Pty worker: inject the slash command, submitting Enter as a separate
          // keystroke (a glued CR is unreliably treated as submit — same pattern
          // as the `/tui default` / bus injects).
          _pty!.write(Uint8List.fromList(utf8.encode('/model $arg')));
          Future.delayed(const Duration(milliseconds: 150), () {
            if (!mounted || _pty == null) return;
            _pty!.write(Uint8List.fromList(utf8.encode('\r')));
          });
        }
      } else if (msg is SetEffortCmd) {
        // The controller's effort changed → follow it (operator 2026-09-24).
        // Workers only: the XO is the source, never a target. Only a standard
        // --effort level is applied (the broker never relays ultracode).
        if (widget.role == Role.controller) return;
        final level = msg.effort.trim().toLowerCase();
        if (!kValidSpawnEfforts.contains(level)) return;
        if (_headless != null) {
          // Headless: a free `/effort` stdin turn — session-only in stream-json
          // mode (verified on claude 2.1.280: no settings.json write). Its reply
          // ("Set effort level to …") updates the transcript header.
          _headless!.sendTurn('/effort $level');
          _transcript?.noteTurnSent('/effort $level');
          return;
        }
        if (_pty != null) {
          // Pty worker: inject the slash command, Enter as a separate keystroke
          // (same pattern as /model). Claude's own status line shows the change.
          _pty!.write(Uint8List.fromList(utf8.encode('/effort $level')));
          Future.delayed(const Duration(milliseconds: 150), () {
            if (!mounted || _pty == null) return;
            _pty!.write(Uint8List.fromList(utf8.encode('\r')));
          });
        }
      } else if (msg is KillCmd) {
        // B3: the broker asked this pane to shut down. Close pty + window.
        _handleKill();
      }
    } catch (e, st) {
      // ignore: avoid_print
      print('[term] _onBrokerInbound handler threw: $e\n$st');
      _terminal.write(
          '\r\n[term] broker message handler error: $e — restart this pane if input is stuck\r\n');
    }
  }

  /// B5: set this window's visibility, remember it, and report it to the broker
  /// (the source of truth for the roster). Used for launch-hide and SetVisible.
  void _applyWindowVisible(bool visible) {
    _windowVisible = visible;
    _busModel.setWindowVisible(visible);
    setWindowVisible(visible);
    _broker?.reportVisibility(visible);
  }

  /// B3: shut this pane down on broker command — kill the pty and exit the
  /// process (which closes the window). Each term is its own OS process, so
  /// exit(0) is the clean window close. B4 checkpoints the work (a commit nudge)
  /// BEFORE the controller issues stop_worker, so this stays a plain teardown.
  void _handleKill() {
    _terminal.write('\r\n[term] stopping this pane (broker request)…\r\n');
    try {
      _broker?.close();
    } catch (_) {}
    // C2b: a headless worker is group-killed + reaped (no zombies/orphans); a
    // pty worker gets the pty kill. Await the headless stop so the group is
    // genuinely gone before we exit, then close the window.
    final hw = _headless;
    if (hw != null) {
      hw.stop().whenComplete(() => exit(0));
      // Safety net: exit even if stop() somehow stalls.
      Future.delayed(const Duration(seconds: 8), () => exit(0));
      return;
    }
    try {
      _pty?.kill();
    } catch (_) {}
    // Brief delay so the pty SIGHUP + broker deregister propagate, then exit.
    Future.delayed(const Duration(milliseconds: 250), () => exit(0));
  }

  /// Open the layout picker from a running terminal, driving the broker's
  /// layout endpoints via this pane's registered `BrokerClient`.
  Future<void> _openLayoutPicker() async {
    final b = _broker;
    if (b == null || !mounted) return;
    await showLayoutPicker(
      context,
      list: b.listLayouts,
      save: b.saveLayout,
      apply: b.applyLayout,
      remove: b.deleteLayout,
    );
  }

  /// Open the Fleet Slots editor (add/remove allocated worker dirs) from a
  /// running controller — the way back to slot config after the launch screen.
  Future<void> _openFleetSlots() async {
    final b = _broker;
    if (b == null || !mounted) return;
    await showFleetSlotsDialog(context, b);
  }

  void _writeControl(String key) {
    String bytes;
    switch (key.toUpperCase()) {
      case 'C-C':
        bytes = '';
        break;
      case 'C-D':
        bytes = '';
        break;
      case 'ESC':
        bytes = '';
        break;
      case 'ENTER':
        bytes = '\r';
        break;
      default:
        return;
    }
    if (_pty == null) {
      // ignore: avoid_print
      print('[term] ControlCmd $key received but _pty is null');
      return;
    }
    _pty!.write(Uint8List.fromList(utf8.encode(bytes)));
  }

  /// Freeze/unfreeze terminal output so the user can scroll back and read
  /// history without it trimming under them. While held, output is buffered and
  /// the pane is kept user-active so the orchestrator leaves it alone.
  void _toggleHold() {
    setState(() => _held = !_held);
    setWindowTitle(_titleString());
    if (_held) {
      _broker?.shipUserInputMarker(); // mark active so /tick skips us while reading
      _heldKeepalive =
          Timer.periodic(const Duration(seconds: 30), (_) {
        _broker?.shipUserInputMarker();
      });
    } else {
      _heldKeepalive?.cancel();
      _heldKeepalive = null;
      if (_heldBuffer.isNotEmpty) {
        _pendingWrite.write(_heldBuffer.toString());
        _heldBuffer.clear();
        _flushPendingWrite();
      }
      _scheduleShipScreen();
    }
  }

  void _togglePauseLocal() {
    // v3: pause is a WORKER-only hand-off guard. The controller's loop is
    // driven by /nostromo-standup /nostromo-standdown, so Cmd+P on a controller
    // is a no-op (it was redundant — and injecting /orchestrate-start/stop into
    // the controller pty duplicated the standup commands).
    if (widget.role == Role.controller) return;
    final next = !_paused;
    setState(() => _paused = next);
    setWindowTitle(_titleString());
    _broker?.setPausedLocal(next);
  }

  @override
  void dispose() {
    _writeFlushTimer?.cancel();
    _screenDebounce?.cancel();
    _shipTimer?.cancel();
    _outputSub?.cancel();
    _utf8ByteSink?.close();
    _inboundSub?.cancel();
    _stateSub?.cancel();
    _ready.dispose();
    _heldKeepalive?.cancel();
    _slotPollTimer?.cancel();
    _headlessRawSub?.cancel();
    _headlessEventSub?.cancel();
    _transcript?.dispose();
    // W3: a pty-less headless child gets NO SIGHUP on window close, so we MUST
    // stop it here (group-kill + reap) or it orphans. Fire-and-forget from
    // dispose (can't await); the group-kill + VM reap complete on their own.
    _headless?.stop();
    _broker?.close();
    _pty?.kill();
    _busModel.dispose();
    _termCtrl.dispose();
    _scrollCtrl.dispose();
    _outerScrollCtrl.dispose();
    super.dispose();
  }

  // ---- LCARS skin (OP-4 PR-2) ----------------------------------------------
  // Built only when nostromoSkin == lcars; the CRT tree below is untouched, so
  // CRT renders byte-identically. The embedded terminal stays a real terminal.

  /// The terminal (or headless transcript) widget — LCARS pane body.
  // RepaintBoundary: give the terminal its OWN raster layer so the sidebar's
  // 600ms cursor-blink and 1s clock setState (and any other sibling repaint) do
  // not re-rasterise the terminal. Measured: without it a sibling setState
  // repaints the terminal every tick; with it, zero. That periodic full-pane
  // re-raster during a scroll is the "a bit janky" feel (scroll_repaint_
  // isolation_test.dart). (OP-4-adjacent term scroll polish, 2026-09-07.)
  Widget _paneTerminal() => RepaintBoundary(
        child: _transcript != null
            ? TranscriptView(model: _transcript!, label: widget.label)
            : _wrapTerminalScroll(TerminalView(
                _terminal,
                autoResize: !(Platform.isLinux && _forceTallTerminal),
                controller: _termCtrl,
                scrollController: _scrollCtrl,
                autofocus: true,
                backgroundOpacity: 1.0,
                padding: const EdgeInsets.all(4),
                theme: nostromoTokens.terminal,
                onKeyEvent: _handleTerminalKeyEvent,
              )),
      );

  /// The NOSTROMO-LINK sidebar — LCARS pane body.
  // RepaintBoundary the sidebar too: its blurred phosphor is expensive to
  // rasterise, so isolating it means a terminal-scroll repaint does not re-raster
  // the sidebar, and its own periodic ticks stay off the terminal's layer.
  Widget _paneSidebar({required bool expanded}) => RepaintBoundary(
        child: BusSidebar(
          model: _busModel,
          role: widget.role,
          label: widget.label,
          expanded: expanded,
          onSetAutoSwap: (v) => _broker?.setAutoSwap(v),
          onSwapAccount: (k) => _broker?.swapAccount(k),
          onSetAccountEnabled: (k, e) => _broker?.setAccountAutoEnabled(k, e),
          onRemoveAccount: (k) => _broker?.removeAccount(k),
          onSetWorkerVisible: (id, v) => _broker?.setPaneVisible(id, v),
          onSpawnSlot: (cwd) => _broker?.spawnWorker(cwd),
          onConfigureSlots: _openFleetSlots,
          dockingApi: _dockingApi,
        ),
      );

  /// LCARS footer status: distinct hue family + text label (colour-blind safe).
  (String, Color) _lcarsStatus() {
    final t = nostromoTokens;
    if (_held || _paused) return ('HELD', t.warn); // gold
    final connected = _connState == BrokerConnectionState.connected ||
        _connState == BrokerConnectionState.reconnected;
    return connected ? ('ONLINE', t.ok) : ('LINK…', t.offline); // anakiwa / grey-violet
  }

  /// The rail hints — same set as the CRT _ShortcutBar, plus the skin toggle.
  List<LcarsRailItem> _lcarsRailHints() => [
        LcarsRailItem(appShortcutLabel('T'), 'new term'),
        if (widget.role == Role.worker)
          LcarsRailItem(appShortcutLabel('P'), 'pause'),
        LcarsRailItem(
            appShortcutLabel('B'),
            switch (_sidebarMode) {
              _SidebarMode.docked => 'bus full',
              _SidebarMode.fullscreen => 'bus hide',
              _SidebarMode.hidden => 'bus dock',
            }),
        LcarsRailItem(appShortcutLabel('S'), 'hold'),
        if (widget.role == Role.controller)
          LcarsRailItem(appShortcutLabel('K'), 'slots'),
        LcarsRailItem(appShortcutLabel('L'), 'layouts'),
        LcarsRailItem(appShortcutLabel('Y'), 'skin'),
        LcarsRailItem(appShortcutLabel('C'), 'copy'),
        LcarsRailItem(appShortcutLabel('/'), 'help'),
        LcarsRailItem(appShortcutLabel('V'), 'paste'),
      ];

  /// The full-bleed LCARS pane (header sweep + rail + terminal well + footer).
  Widget _buildLcarsPane() {
    final content = Stack(
      fit: StackFit.expand,
      children: [
        Row(
          children: [
            Expanded(
              child: Padding(
                padding: const EdgeInsets.all(2),
                // Fullscreen sidebar covers the terminal: keep it laid out at
                // its docked size (no pty resize) but skip painting it.
                child: Offstage(
                  offstage: _sidebarMode == _SidebarMode.fullscreen,
                  child: _paneTerminal(),
                ),
              ),
            ),
            // The docked rail keeps its width in fullscreen (same terminal
            // size) but renders nothing — the overlay below is the only live
            // sidebar, instead of two sets of timers + repaints.
            if (_sidebarMode != _SidebarMode.hidden)
              SizedBox(
                width: kSidebarDockedWidth,
                child: _sidebarMode == _SidebarMode.fullscreen
                    ? null
                    : _paneSidebar(expanded: false),
              ),
          ],
        ),
        if (_sidebarMode == _SidebarMode.fullscreen)
          Positioned.fill(child: _paneSidebar(expanded: true)),
      ],
    );
    final (statusLabel, statusColor) = _lcarsStatus();
    return LcarsPaneScaffold(
      isController: widget.role == Role.controller,
      callsign: widget.label,
      subtitle:
          '${widget.role == Role.controller ? 'XO' : 'CREW'}  ${_connDot()}',
      directive:
          _sidebarMode == _SidebarMode.docked ? _activity : null,
      statusLabel: statusLabel,
      statusColor: statusColor,
      held: _held || _paused,
      hints: _lcarsRailHints(),
      content: content,
    );
  }

  Color _borderColor() {
    // Display-only role hue from the token seam. Wire values controller/worker
    // stay FROZEN; crt carries the same hexes as before → byte-identical.
    return nostromoTokens
        .railColor(isController: widget.role == Role.controller);
  }

  String _connDot() {
    switch (_connState) {
      case BrokerConnectionState.offline:
        return '○';
      case BrokerConnectionState.connected:
      case BrokerConnectionState.reconnected:
        return '●';
    }
  }

  Size _measureTermCell() {
    final tp = TextPainter(
      text: const TextSpan(
        text: 'mmmmmmmmmm',
        style: TextStyle(fontFamily: 'monospace', fontSize: 13.0, height: 1.2),
      ),
      textDirection: TextDirection.ltr,
    )..layout();
    final size = Size(tp.width / 10.0, tp.height);
    tp.dispose();
    return size;
  }

  /// Linux/VNC scrollback (Claude Code runs in the alt-screen buffer, no
  /// scrollback; wheel-to-app does not scroll over VNC). Force the pty tall
  /// (_kTallRows rows) and scroll the rendered terminal with a Flutter
  /// scrollable: draggable scrollbar + manual wheel handler. Pins to the bottom
  /// (input + latest); scroll UP for history. macOS keeps native scroll.
  Widget _wrapTerminalScroll(Widget child) {
    // Passthrough unless we're forcing the pty tall (see _forceTallTerminal).
    // With `tui: default`, native xterm.dart scrollback + wheel scrolling make
    // the tall-pty wrapper unnecessary and let the terminal be pane-sized.
    if (!Platform.isLinux || !_forceTallTerminal) return child;
    final cell = _cellSize ??= _measureTermCell();
    final tallH = _kTallRows * cell.height + 8.0;
    return LayoutBuilder(
      builder: (context, constraints) {
        final usableW = constraints.maxWidth - 8.0;
        final cols = (usableW / cell.width).floor().clamp(20, 500);
        WidgetsBinding.instance.addPostFrameCallback((_) {
          if (!mounted) return;
          if (_termCols != cols) {
            _termCols = cols;
            _terminal.resize(cols, _kTallRows);
          }
          if (!_didTermInitialScroll &&
              _outerScrollCtrl.hasClients &&
              _outerScrollCtrl.position.maxScrollExtent > 0) {
            _outerScrollCtrl.jumpTo(_outerScrollCtrl.position.maxScrollExtent);
            _didTermInitialScroll = true;
          }
        });
        return Listener(
          onPointerSignal: (event) {
            if (event is PointerScrollEvent && _outerScrollCtrl.hasClients) {
              final pos = _outerScrollCtrl.position;
              final t = (pos.pixels + event.scrollDelta.dy)
                  .clamp(pos.minScrollExtent, pos.maxScrollExtent);
              if (t != pos.pixels) _outerScrollCtrl.jumpTo(t);
            }
          },
          child: Scrollbar(
            controller: _outerScrollCtrl,
            thumbVisibility: true,
            child: SingleChildScrollView(
              controller: _outerScrollCtrl,
              child: SizedBox(height: tallH, child: child),
            ),
          ),
        );
      },
    );
  }

  @override
  Widget build(BuildContext context) {
    return Shortcuts(
      shortcuts: {
        appShortcut(LogicalKeyboardKey.keyP): const _TogglePauseIntent(),
        appShortcut(LogicalKeyboardKey.keyT): const SpawnAnotherIntent(),
        appShortcut(LogicalKeyboardKey.keyB): const _ToggleSidebarIntent(),
        appShortcut(LogicalKeyboardKey.keyS): const _ToggleHoldIntent(),
        appShortcut(LogicalKeyboardKey.keyL): const LayoutIntent(),
        appShortcut(LogicalKeyboardKey.keyY): const ThemeCycleIntent(),
        appShortcut(LogicalKeyboardKey.slash): const HelpIntent(),
        if (widget.role == Role.controller)
          appShortcut(LogicalKeyboardKey.keyK): const FleetSlotsIntent(),
      },
      child: Actions(
        actions: {
          ThemeCycleIntent: CallbackAction<ThemeCycleIntent>(
            onInvoke: (_) {
              cycleThemeSkin();
              return null;
            },
          ),
          _TogglePauseIntent: CallbackAction<_TogglePauseIntent>(
            onInvoke: (_) => _togglePauseLocal(),
          ),
          FleetSlotsIntent: CallbackAction<FleetSlotsIntent>(
            onInvoke: (_) {
              _openFleetSlots();
              return null;
            },
          ),
          _ToggleSidebarIntent: CallbackAction<_ToggleSidebarIntent>(
            onInvoke: (_) {
              setState(() {
                // Cycle docked → fullscreen → hidden → docked.
                _sidebarMode = switch (_sidebarMode) {
                  _SidebarMode.docked => _SidebarMode.fullscreen,
                  _SidebarMode.fullscreen => _SidebarMode.hidden,
                  _SidebarMode.hidden => _SidebarMode.docked,
                };
              });
              return null;
            },
          ),
          _ToggleHoldIntent: CallbackAction<_ToggleHoldIntent>(
            onInvoke: (_) {
              _toggleHold();
              return null;
            },
          ),
          SpawnAnotherIntent: CallbackAction<SpawnAnotherIntent>(
            onInvoke: (_) {
              spawnAnotherTerm();
              return null;
            },
          ),
          LayoutIntent: CallbackAction<LayoutIntent>(
            onInvoke: (_) {
              _openLayoutPicker();
              return null;
            },
          ),
          HelpIntent: CallbackAction<HelpIntent>(
            onInvoke: (_) {
              showNostromoHelp(context);
              return null;
            },
          ),
        },
        child: Focus(
          autofocus: true,
          child: Scaffold(
            // OP-4 PR-2: the LCARS skin renders a full-bleed Okudagram frame;
            // every other skin (crt default, dark, light) keeps the existing
            // chrome UNCHANGED — so CRT is byte-identical.
            body: nostromoSkin == NostromoSkin.lcars
                ? _buildLcarsPane()
                : Container(
              decoration: BoxDecoration(
                border:
                    Border.all(color: _borderColor(), width: 2),
              ),
              child: Column(
                children: [
                  _Statusbar(
                    text:
                        '${_titleString()}  ${_connDot()}'
                        '${_held ? '  ⏸ HELD (${appShortcutLabel('S')})' : ''}',
                    paused: _paused,
                    role: widget.role,
                  ),
                  // ActivityBanner is terminal-related — hidden in fullscreen.
                  if (_sidebarMode == _SidebarMode.docked)
                    ActivityBanner(directive: _activity, model: _busModel),
                  // A single live TerminalView underneath, with the sidebar
                  // composited per mode:
                  //  - docked: terminal Expanded beside the 312px rail.
                  //  - fullscreen: the docked layout stays laid out underneath
                  //    (so the terminal/pty keep their real docked cols/rows —
                  //    no resize churn) and the expanded sidebar overlays it.
                  //  - hidden: terminal full-width, no rail (a genuine resize —
                  //    the terminal really does get the extra width).
                  Expanded(
                    child: Stack(
                      fit: StackFit.expand,
                      children: [
                        Row(
                          children: [
                            Expanded(
                              // Fullscreen sidebar covers the terminal: keep it
                              // laid out at its docked size (no pty resize) but
                              // skip painting it.
                              child: Offstage(
                               offstage:
                                   _sidebarMode == _SidebarMode.fullscreen,
                               child: Padding(
                                padding: const EdgeInsets.all(2),
                                // C3: a headless worker renders the hybrid
                                // TranscriptView; everything else is the pty
                                // TerminalView.
                                // RepaintBoundary: isolate the terminal's raster
                                // layer from the sidebar's 600ms/1s setState so a
                                // sidebar tick never re-rasterises the terminal
                                // mid-scroll (see scroll_repaint_isolation_test).
                                child: RepaintBoundary(
                                  child: _transcript != null
                                      ? TranscriptView(
                                          model: _transcript!, label: widget.label)
                                      : _wrapTerminalScroll(TerminalView(
                                          _terminal,
                                          // Auto-size the pty to the rendered pane
                                          // unless we're forcing it tall on Linux.
                                          autoResize: !(Platform.isLinux &&
                                              _forceTallTerminal),
                                          controller: _termCtrl,
                                          scrollController: _scrollCtrl,
                                          autofocus: true,
                                          backgroundOpacity: 1.0,
                                          padding: const EdgeInsets.all(4),
                                          theme: nostromoTokens.terminal,
                                          onKeyEvent: _handleTerminalKeyEvent,
                                        )),
                                ),
                              ),
                             ),
                            ),
                            // Reserve the docked rail in docked AND fullscreen so
                            // the terminal width (and pty size) doesn't change
                            // when overlaying the expanded sidebar.
                            // In fullscreen the reserved rail renders nothing:
                            // the overlay is the only live sidebar (not two sets
                            // of timers + repaints).
                            if (_sidebarMode != _SidebarMode.hidden)
                              SizedBox(
                                width: kSidebarDockedWidth,
                                // RepaintBoundary: isolate the sidebar's periodic
                                // repaints from the terminal (see _paneTerminal).
                                child: _sidebarMode == _SidebarMode.fullscreen
                                    ? null
                                    : RepaintBoundary(
                                  child: BusSidebar(
                                    model: _busModel,
                                    role: widget.role,
                                    label: widget.label,
                                    onSetAutoSwap: (v) => _broker?.setAutoSwap(v),
                                    onSwapAccount: (k) => _broker?.swapAccount(k),
                                    onSetAccountEnabled: (k, e) =>
                                        _broker?.setAccountAutoEnabled(k, e),
                                    onRemoveAccount: (k) => _broker?.removeAccount(k),
                                    onSetWorkerVisible: (id, v) =>
                                        _broker?.setPaneVisible(id, v),
                                    onSpawnSlot: (cwd) =>
                                        _broker?.spawnWorker(cwd),
                                    onConfigureSlots: _openFleetSlots,
                                    dockingApi: _dockingApi,
                                  ),
                                ),
                              ),
                          ],
                        ),
                        // fullscreen: expanded sidebar overlays the whole area.
                        if (_sidebarMode == _SidebarMode.fullscreen)
                          Positioned.fill(
                            child: RepaintBoundary(
                              child: BusSidebar(
                                model: _busModel,
                                role: widget.role,
                                label: widget.label,
                                expanded: true,
                                onSetAutoSwap: (v) => _broker?.setAutoSwap(v),
                                onSwapAccount: (k) => _broker?.swapAccount(k),
                                onSetAccountEnabled: (k, e) =>
                                    _broker?.setAccountAutoEnabled(k, e),
                                onRemoveAccount: (k) => _broker?.removeAccount(k),
                                onSetWorkerVisible: (id, v) =>
                                    _broker?.setPaneVisible(id, v),
                                onSpawnSlot: (cwd) => _broker?.spawnWorker(cwd),
                                onConfigureSlots: _openFleetSlots,
                                dockingApi: _dockingApi,
                              ),
                            ),
                          ),
                      ],
                    ),
                  ),
                  _ShortcutBar(shortcuts: [
                    (keys: appShortcutLabel('T'), label: 'new term'),
                    // v3: pause is a worker-only hand-off guard (the controller
                    // loop is /nostromo-standup-controlled).
                    if (widget.role == Role.worker)
                      (keys: appShortcutLabel('P'), label: 'pause'),
                    (
                      // Label shows what the sidebar key does NEXT in the cycle.
                      keys: appShortcutLabel('B'),
                      label: switch (_sidebarMode) {
                        _SidebarMode.docked => 'bus full',
                        _SidebarMode.fullscreen => 'bus hide',
                        _SidebarMode.hidden => 'bus dock',
                      }
                    ),
                    (keys: appShortcutLabel('S'), label: 'hold'),
                    if (widget.role == Role.controller)
                      (keys: appShortcutLabel('K'), label: 'slots'),
                    (keys: appShortcutLabel('L'), label: 'layouts'),
                    (keys: appShortcutLabel('C'), label: 'copy'),
                    (keys: appShortcutLabel('/'), label: 'help'),
                    (keys: appShortcutLabel('V'), label: 'paste'),
                  ]),
                ],
              ),
            ),
          ),
        ),
      ),
    );
  }
}

/// Cmd+B sidebar layout mode, cycled docked → fullscreen → hidden → docked.
/// `docked` = terminal + 312px rail; `fullscreen` = the NOSTROMO-LINK sidebar
/// overlays the content area (terminal kept alive at its docked size beneath);
/// `hidden` = terminal full-width, no sidebar.
enum _SidebarMode { docked, fullscreen, hidden }

class _TogglePauseIntent extends Intent {
  const _TogglePauseIntent();
}

class _ToggleSidebarIntent extends Intent {
  const _ToggleSidebarIntent();
}

class _ToggleHoldIntent extends Intent {
  const _ToggleHoldIntent();
}

class _Statusbar extends StatelessWidget {
  final String text;
  final bool paused;
  final Role role;
  const _Statusbar(
      {required this.text, required this.paused, required this.role});

  @override
  Widget build(BuildContext context) {
    return Container(
      width: double.infinity,
      padding: const EdgeInsets.symmetric(horizontal: 10, vertical: 4),
      color: paused
          ? Colors.amber.shade900.withValues(alpha: 0.45)
          : Colors.black.withValues(alpha: 0.3),
      child: Text(
        text,
        style: const TextStyle(
            fontFamily: kMonoFontFamily,
            fontFamilyFallback: kMonoFontFallback,
            fontSize: 12,
            color: Colors.white),
      ),
    );
  }
}

/// Bottom shortcut hint bar. Compact, low-contrast — designed to live with
/// you without distracting from the terminal content above.
class _ShortcutBar extends StatelessWidget {
  final List<({String keys, String label})> shortcuts;
  const _ShortcutBar({required this.shortcuts});

  @override
  Widget build(BuildContext context) {
    return Container(
      width: double.infinity,
      padding: const EdgeInsets.symmetric(horizontal: 10, vertical: 3),
      color: Colors.black.withValues(alpha: 0.35),
      child: Wrap(
        spacing: 14,
        runSpacing: 2,
        children: [
          for (final s in shortcuts)
            RichText(
              text: TextSpan(
                style: const TextStyle(
                    fontFamily: kMonoFontFamily,
                    fontFamilyFallback: kMonoFontFallback,
                    fontSize: 11,
                    color: Colors.white60),
                children: [
                  TextSpan(
                    text: s.keys,
                    style: const TextStyle(color: Colors.white),
                  ),
                  const TextSpan(text: '  '),
                  TextSpan(text: s.label),
                ],
              ),
            ),
        ],
      ),
    );
  }
}
