import 'dart:async';
import 'dart:convert';

import 'package:flutter/cupertino.dart';
import 'package:flutter/material.dart' show ThemeMode;
import 'package:flutter_riverpod/flutter_riverpod.dart';
import 'package:macos_ui/macos_ui.dart';
import 'package:screen_retriever/screen_retriever.dart';
import 'package:shared_preferences/shared_preferences.dart';
import 'package:window_manager/window_manager.dart';

import 'src/ui/shell.dart';

const _prefsKey = 'window_bounds_v1';
const _defaultSize = Size(900, 720);
const _minSize = Size(640, 480);

Future<void> main() async {
  if (!const bool.fromEnvironment('NOSTROMO_LIVE_OPT_IN')) {
    runApp(const Directionality(
      textDirection: TextDirection.ltr,
      child: Center(child: Text('NOSTROMO review • Live connections disabled. See the README for the offline demo.')),
    ));
    return;
  }
  WidgetsFlutterBinding.ensureInitialized();
  await windowManager.ensureInitialized();

  // Restore last bounds, clamped to a visible display. Falls back to
  // centered on the primary display if the saved rect is offscreen (e.g.
  // external monitor disconnected since last run).
  final bounds = await _restoreClampedBounds();

  final options = WindowOptions(
    size: bounds.size,
    minimumSize: _minSize,
    center: false,
    title: 'Claude Observer',
    titleBarStyle: TitleBarStyle.normal,
  );
  await windowManager.waitUntilReadyToShow(options, () async {
    await windowManager.setBounds(bounds);
    await windowManager.show();
    await windowManager.focus();
  });

  runApp(const ProviderScope(child: ObserverApp()));
}

Future<Rect> _restoreClampedBounds() async {
  Rect candidate;
  try {
    final prefs = await SharedPreferences.getInstance();
    final raw = prefs.getString(_prefsKey);
    if (raw == null || raw.isEmpty) {
      candidate = Rect.fromLTWH(0, 0, _defaultSize.width, _defaultSize.height);
    } else {
      final j = jsonDecode(raw) as Map<String, dynamic>;
      candidate = Rect.fromLTWH(
        (j['x'] as num?)?.toDouble() ?? 0,
        (j['y'] as num?)?.toDouble() ?? 0,
        (j['w'] as num?)?.toDouble() ?? _defaultSize.width,
        (j['h'] as num?)?.toDouble() ?? _defaultSize.height,
      );
    }
  } catch (_) {
    candidate = Rect.fromLTWH(0, 0, _defaultSize.width, _defaultSize.height);
  }
  return _clampToVisible(candidate);
}

Future<Rect> _clampToVisible(Rect rect) async {
  try {
    final displays = await screenRetriever.getAllDisplays();
    // Accept the rect if any display's visible area overlaps at least a
    // tolerance band of the title bar area.
    const tolerance = 60.0;
    final topLeftBand = Rect.fromLTWH(rect.left, rect.top, rect.width, tolerance);
    final anyVisible = displays.any((d) {
      final v = d.visiblePosition ?? const Offset(0, 0);
      final s = d.visibleSize ?? d.size;
      final bounds = Rect.fromLTWH(v.dx, v.dy, s.width, s.height);
      return bounds.overlaps(topLeftBand);
    });
    if (anyVisible) return rect;
    // Fall back to centered on the primary display.
    final primary = await screenRetriever.getPrimaryDisplay();
    final pSize = primary.visibleSize ?? primary.size;
    final pPos = primary.visiblePosition ?? const Offset(0, 0);
    final w = rect.width.clamp(_minSize.width, pSize.width);
    final h = rect.height.clamp(_minSize.height, pSize.height);
    return Rect.fromLTWH(
      pPos.dx + (pSize.width - w) / 2,
      pPos.dy + (pSize.height - h) / 2,
      w,
      h,
    );
  } catch (_) {
    return rect;
  }
}

class ObserverApp extends StatefulWidget {
  const ObserverApp({super.key});

  @override
  State<ObserverApp> createState() => _ObserverAppState();
}

class _ObserverAppState extends State<ObserverApp> with WindowListener {
  Timer? _saveDebounce;

  @override
  void initState() {
    super.initState();
    windowManager.addListener(this);
  }

  @override
  void dispose() {
    _saveDebounce?.cancel();
    windowManager.removeListener(this);
    super.dispose();
  }

  void _queueSave() {
    _saveDebounce?.cancel();
    _saveDebounce = Timer(const Duration(milliseconds: 500), _persistBounds);
  }

  Future<void> _persistBounds() async {
    try {
      final b = await windowManager.getBounds();
      final prefs = await SharedPreferences.getInstance();
      await prefs.setString(
        _prefsKey,
        jsonEncode({
          'x': b.left,
          'y': b.top,
          'w': b.width,
          'h': b.height,
        }),
      );
    } catch (_) {
      /* best-effort */
    }
  }

  @override
  void onWindowResize() => _queueSave();

  @override
  void onWindowResized() => _queueSave();

  @override
  void onWindowMove() => _queueSave();

  @override
  void onWindowMoved() => _queueSave();

  @override
  Widget build(BuildContext context) {
    return MacosApp(
      title: 'Claude Observer',
      theme: MacosThemeData.light(),
      darkTheme: MacosThemeData.dark(),
      themeMode: ThemeMode.system,
      debugShowCheckedModeBanner: false,
      home: const _Home(),
    );
  }
}

class _Home extends StatelessWidget {
  const _Home();

  @override
  Widget build(BuildContext context) {
    return const MacosWindow(
      child: ObserverShell(),
    );
  }
}
