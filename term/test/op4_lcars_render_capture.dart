// OP-4 render-VERIFICATION capture (DIRECTIVE #4 / OP-6): produce real PNGs of the term
// chrome under crt AND lcars so the XO can look at the pixels. `theme_apply_test.dart` proves
// the seam APPLIES; it deliberately tests the mechanism, not the look. Nothing in the suite
// has ever rendered the term LCARS surface to an image — so "built + verified on both
// surfaces" (OP-4 DoD) is unmet for the term half. This is the harness for that evidence.
//
// 🚧 SKIPPED under plain `flutter test` on a HEADLESS box, and here is the finding, measured:
// the tester runs the engine with `--enable-software-rendering`, under which rasterising a
// RepaintBoundary to an image never completes — `toImage` awaits a frame the fake-async clock
// never advances, and `toImageSync().toByteData(png)` blocks on a raster that never runs. Both
// were confirmed by CPU sampling: ~0.7s of work, then 0% CPU forever (a deadlock, not slow
// compute). So this capture MUST run on a real device/desktop (a Linux/macOS `flutter run`
// target or `integration_test -d <device>`), where rasterisation is real. Left in the tree,
// skipped, so the harness + the recipe (toImageSync in the fake zone, toByteData under
// runAsync) are preserved for a device run rather than re-derived.
//
// To run it deliberately on a device: remove the @Skip and
//   flutter test test/op4_lcars_render_capture.dart -d <device>
// PNGs land in <repo>/reports/orchestrator/op4-term-render-2026-09-07/.
@Skip('render capture deadlocks under flutter_test --enable-software-rendering; run on a device')
library;
import 'dart:io';
import 'dart:ui' as ui;

import 'package:flutter/material.dart';
import 'package:flutter/rendering.dart';
import 'package:flutter/services.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:term/src/broker_client.dart';
import 'package:term/src/ui/bus_sidebar.dart';
import 'package:term/src/ui/theme/lcars_chrome.dart';
import 'package:term/src/ui/theme/nostromo_tokens.dart';

const _outDir = '/home/reviewer/src/cso-w5/reports/orchestrator/op4-term-render-2026-09-07';

BusEventSummary _ev(int id) => BusEventSummary(
    id, 'ctrl', 'git_push', 'pull please — origin/main advanced', 1700000000000,
    const ['w1', 'w2'], const []);

PaneRosterEntry _pane(String label, String topic) => PaneRosterEntry(
    'id-$label', label, 'worker', true, false, false, true, 5, 0, 0, topic, true);

Future<void> _capture(WidgetTester tester, GlobalKey key, String name,
    {double pixelRatio = 2.0}) async {
  final boundary = tester.renderObject<RenderRepaintBoundary>(find.byKey(key));
  // toImageSync, not toImage. Under the test tester's `--enable-software-rendering`
  // the ASYNC `toImage` awaits a frame the fake-async clock never advances, so it
  // deadlocks (0.7s of work then 0% CPU forever — measured, twice). `toImageSync`
  // rasterises immediately with no frame-completion await. The PNG ENCODE is still
  // genuinely off-zone, so `toByteData` runs under runAsync.
  final image = boundary.toImageSync(pixelRatio: pixelRatio);
  final data = await tester.runAsync(() => image.toByteData(format: ui.ImageByteFormat.png));
  final bytes = data!.buffer.asUint8List();
  final f = File('$_outDir/$name.png');
  await f.parent.create(recursive: true);
  await f.writeAsBytes(bytes);
  // ignore: avoid_print
  print('  wrote $name.png (${bytes.length} bytes)');
}

Widget _framed(GlobalKey key, Size size, Widget child) => MaterialApp(
      debugShowCheckedModeBanner: false,
      theme: ThemeData.dark(useMaterial3: true).copyWith(extensions: [nostromoTokens]),
      home: Scaffold(
        body: Center(
          child: RepaintBoundary(
            key: key,
            child: SizedBox(width: size.width, height: size.height, child: child),
          ),
        ),
      ),
    );

BusSidebarModel _model() => BusSidebarModel()
  ..markBooted()
  ..setSelfPaneId('id-w1')
  ..setLink(BrokerConnectionState.connected)
  ..ingestFeed(GlobalBusFeedCmd(_ev(1), [_pane('w1', 'wiring the console UI'), _pane('w2', 'bridge TLS + console-auth')]))
  ..ingestFeed(GlobalBusFeedCmd(_ev(2), [_pane('w1', 'wiring the console UI'), _pane('w2', 'bridge TLS + console-auth')]));

Widget _lcarsFrame() => LcarsPaneScaffold(
      isController: true,
      callsign: 'DALLAS',
      subtitle: 'XO',
      directive: 'orchestrating the fleet — hold the line',
      statusLabel: 'ONLINE',
      statusColor: NostromoTokens.lcars.ok,
      held: false,
      hints: const [
        LcarsRailItem('C-S-T', 'new term'),
        LcarsRailItem('C-S-Y', 'skin'),
        LcarsRailItem('C-S-B', 'sidebar'),
      ],
      content: const ColoredBox(color: Colors.black, child: SizedBox.expand()),
    );

void main() {
  if (!const bool.fromEnvironment('NOSTROMO_LIVE_OPT_IN')) return;
  setUpAll(() async {
    // Load the bundled Antonio so LCARS display text renders as glyphs, not the
    // flutter-test box font. Mono chrome falls back (no Menlo on Linux) — noted.
    final loader = FontLoader('Antonio')..addFont(rootBundle.load('assets/fonts/Antonio.ttf'));
    await loader.load();
  });
  tearDown(() => setNostromoSkin(NostromoSkin.crt));

  // FIRST and guaranteed: the LCARS pane frame — static, no blur, the OP-4 PR-2
  // centerpiece. Its own test so nothing downstream can block this render.
  testWidgets('capture: LCARS pane frame (the OP-4 PR-2 chrome)', (tester) async {
    await tester.binding.setSurfaceSize(const Size(1000, 820));
    setNostromoSkin(NostromoSkin.lcars);
    final k = GlobalKey();
    await tester.pumpWidget(_framed(k, const Size(920, 760), _lcarsFrame()));
    await tester.pump(const Duration(milliseconds: 200));
    await _capture(tester, k, 'lcars-pane-frame', pixelRatio: 2.0);
    expect(tester.takeException(), isNull);
  });

  // The NOSTROMO-LINK sidebar carries the residual green glows (#00FF66 shadows);
  // rendering it under lcars SHOWS whether green survives. Low pixel ratio because
  // the phosphor blur is expensive under toImage. Each skin its own test.
  for (final skin in [NostromoSkin.crt, NostromoSkin.lcars]) {
    testWidgets('capture: NOSTROMO-LINK sidebar under ${skin.id}', (tester) async {
      await tester.binding.setSurfaceSize(const Size(360, 820));
      setNostromoSkin(skin);
      final k = GlobalKey();
      await tester.pumpWidget(_framed(k, const Size(260, 760),
          BusSidebar(model: _model(), role: Role.worker, label: 'w1')));
      await tester.pump(const Duration(milliseconds: 200));
      await _capture(tester, k, 'sidebar-${skin.id}', pixelRatio: 1.0);
      expect(tester.takeException(), isNull);
    });
  }
}
