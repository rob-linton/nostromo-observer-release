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
}
