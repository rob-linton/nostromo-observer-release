// Render-capture for the ROSTER idle-vs-working indicator (DIRECTIVE #4 — a real
// PNG of the served surface for the XO to look at). Renders the NOSTROMO-LINK
// sidebar with one WORK node, one IDLE node, one ERR node and one RDY (pty)
// node, and writes a PNG the XO reviews.
//
// MUST run on a real device (real rasterisation) — under `flutter-tester`'s
// software renderer toImage deadlocks (see test/op4_lcars_render_capture.dart):
//
//   flutter test integration_test/roster_state_capture_test.dart -d linux
//
// PNG lands in <repo>/reports/orchestrator/roster-state-2026-09-09/roster.png.
import 'dart:io';
import 'dart:ui' as ui;

import 'package:flutter/material.dart';
import 'package:flutter/rendering.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:integration_test/integration_test.dart';
import 'package:term/src/broker_client.dart';
import 'package:term/src/ui/bus_sidebar.dart';

const _outDir =
    '/home/reviewer/src/cso-w4/reports/orchestrator/roster-state-2026-09-09';

PaneRosterEntry _pane(String label, String state,
        {String role = 'worker', bool ready = true, int idle = 5}) =>
    PaneRosterEntry('id-$label', label, role, ready, false, false, true, 3, 0,
        idle, '', true, state);

Future<void> _capture(WidgetTester tester, GlobalKey key, String name,
    {double pixelRatio = 2.0}) async {
  final boundary = tester.renderObject<RenderRepaintBoundary>(find.byKey(key));
  final image = boundary.toImageSync(pixelRatio: pixelRatio);
  final data =
      await tester.runAsync(() => image.toByteData(format: ui.ImageByteFormat.png));
  final bytes = data!.buffer.asUint8List();
  final f = File('$_outDir/$name.png');
  await f.parent.create(recursive: true);
  await f.writeAsBytes(bytes);
  // ignore: avoid_print
  print('  wrote $name.png (${bytes.length} bytes)');
}

void main() {
  if (!const bool.fromEnvironment('NOSTROMO_LIVE_OPT_IN')) return;
  IntegrationTestWidgetsFlutterBinding.ensureInitialized();

  testWidgets('roster: WORK / IDLE / ERR / RDY render capture', (tester) async {
    final key = GlobalKey();
    final model = BusSidebarModel()
      ..markBooted()
      ..setSelfPaneId('id-xo')
      ..ingestFeed(GlobalBusFeedCmd(null, [
        _pane('xo', 'ready', role: 'controller'),
        _pane('crew-1', 'working', idle: 2),
        _pane('crew-2', 'idle', idle: 47),
        _pane('crew-3', 'error', idle: 8),
        _pane('crew-4', 'working', idle: 1),
      ]));

    await tester.pumpWidget(MaterialApp(
      home: Scaffold(
        body: Center(
          child: RepaintBoundary(
            key: key,
            child: SizedBox(
              width: 300,
              height: 720,
              child:
                  BusSidebar(model: model, role: Role.controller, label: 'xo'),
            ),
          ),
        ),
      ),
    ));
    // Settle layout + one blink/clock tick (the sidebar's periodic timers never
    // quiesce, so pump a fixed span rather than pumpAndSettle).
    await tester.pump(const Duration(milliseconds: 400));

    // Sanity: the four states are actually on screen before we snapshot.
    expect(find.textContaining('WORK', findRichText: true), findsWidgets);
    expect(find.textContaining('IDLE', findRichText: true), findsWidgets);
    expect(find.textContaining('ERR', findRichText: true), findsWidgets);
    expect(find.textContaining('RDY', findRichText: true), findsWidgets);

    await _capture(tester, key, 'roster');

    await tester.pumpWidget(const SizedBox()); // dispose periodic timers
    await tester.pump(const Duration(seconds: 1));
  });
}
