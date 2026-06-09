import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:term/src/broker_client.dart';
import 'package:term/src/ui/activity_banner.dart';
import 'package:term/src/ui/bus_sidebar.dart';

BusEventSummary _ev(int id, {List<String> delivered = const ['w1']}) =>
    BusEventSummary(id, 'ctrl', 'git_push', 'pull please everyone', 1700000000000,
        delivered, const []);

PaneRosterEntry _pane(String label) => PaneRosterEntry(
    'id-$label', label, 'worker', true, false, false, true, 5, 0, 0, 'doing work');

void main() {
  testWidgets('BusSidebar renders dashboard without layout exceptions',
      (tester) async {
    final model = BusSidebarModel()
      ..markBooted()
      ..setSelfPaneId('id-w1')
      ..ingestFeed(GlobalBusFeedCmd(_ev(1), [_pane('w1'), _pane('sampleproject2')]))
      ..ingestFeed(GlobalBusFeedCmd(_ev(2), [_pane('w1'), _pane('sampleproject2')]));

    await tester.pumpWidget(MaterialApp(
      home: Scaffold(
        body: SizedBox(
          width: 260,
          height: 600,
          child: BusSidebar(model: model, role: Role.worker, label: 'w1'),
        ),
      ),
    ));
    await tester.pump(const Duration(milliseconds: 100));
    expect(tester.takeException(), isNull);
    // Roster + log content is present.
    expect(find.textContaining('NODE w1'), findsOneWidget);
  });

  testWidgets('BusSidebar renders boot view without exceptions',
      (tester) async {
    final model = BusSidebarModel()..setLink(BrokerConnectionState.connected);
    await tester.pumpWidget(MaterialApp(
      home: Scaffold(
        body: SizedBox(
          width: 260,
          height: 600,
          child: BusSidebar(model: model, role: Role.controller, label: 'ctrl'),
        ),
      ),
    ));
    await tester.pump(const Duration(milliseconds: 200));
    expect(tester.takeException(), isNull);
  });

  testWidgets('ActivityBanner renders (empty + with directive) without exceptions',
      (tester) async {
    // empty → STANDING BY fallback
    await tester.pumpWidget(MaterialApp(
      home: Scaffold(body: ActivityBanner(directive: '', model: BusSidebarModel())),
    ));
    await tester.pump(const Duration(seconds: 1));
    expect(tester.takeException(), isNull);
    expect(find.byType(ActivityBanner), findsOneWidget);

    // with a directive
    await tester.pumpWidget(MaterialApp(
      home: Scaffold(
        body: ActivityBanner(
            directive: 'Refactor the bus broadcast path',
            model: BusSidebarModel()),
      ),
    ));
    await tester.pump(const Duration(seconds: 1));
    expect(tester.takeException(), isNull);

    // Dispose the banner so its periodic/marquee timers are cancelled (no
    // pending-timer teardown failure), then drain any in-flight one-shots.
    await tester.pumpWidget(const SizedBox());
    await tester.pump(const Duration(seconds: 3));
    expect(tester.takeException(), isNull);
  });

  testWidgets('BusSidebar fullscreen (expanded) wraps a long payload',
      (tester) async {
    final longPayload =
        'pull please everyone, this is a deliberately long bus payload that '
        'must wrap onto multiple lines in fullscreen mode so the full message '
        'is readable rather than clipped to one line';
    final model = BusSidebarModel()
      ..markBooted()
      ..setSelfPaneId('id-w1')
      ..ingestFeed(GlobalBusFeedCmd(
          BusEventSummary(1, 'ctrl', 'git_push', longPayload, 1700000000000,
              const ['w1'], const []),
          [_pane('w1')]))
      // A newer event so the long-payload row is NOT the newest — the newest
      // row uses a typewriter reveal driven by a post-mount model change, which
      // wouldn't have fired in a static pump. Non-newest rows render in full.
      ..ingestFeed(GlobalBusFeedCmd(
          BusEventSummary(2, 'ctrl', 'k', 'newer', 1700000001000,
              const ['w1'], const []),
          [_pane('w1')]));

    await tester.pumpWidget(MaterialApp(
      home: Scaffold(
        body: SizedBox(
          // Full-width content area (terminal hidden) — fullscreen layout.
          width: 800,
          height: 600,
          child: BusSidebar(
              model: model, role: Role.worker, label: 'w1', expanded: true),
        ),
      ),
    ));
    await tester.pump(const Duration(milliseconds: 200));
    expect(tester.takeException(), isNull);
    // The full payload (untruncated) is present and wrapped (no '…' ellipsis).
    expect(find.textContaining('readable rather than clipped'), findsOneWidget);
  });
}
