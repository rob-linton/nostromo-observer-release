// S3.6 — the DOCKING panel is present on the XO (controller) window and absent
// on crew (worker) windows, and renders read-only when the broker pairing is
// not yet wired (api == null).
import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:term/src/broker_client.dart';
import 'package:term/src/docking.dart';
import 'package:term/src/ui/bus_sidebar.dart';
import 'package:term/src/ui/docking_panel.dart';

BusEventSummary _ev(int id) =>
    BusEventSummary(id, 'ctrl', 'k', 'p', 1700000000000, const ['w1'], const []);

PaneRosterEntry _pane(String label) => PaneRosterEntry(
    'id-$label', label, 'worker', true, false, false, true, 0, 0, 0, '', true);

Widget _sidebar(Role role, {DockingApi? api}) {
  final model = BusSidebarModel()
    ..markBooted()
    ..setSelfPaneId('id-w1')
    ..ingestFeed(GlobalBusFeedCmd(_ev(1), [_pane('w1')]));
  return MaterialApp(
    home: Scaffold(
      body: SizedBox(
        width: 340,
        height: 800,
        child: BusSidebar(
            model: model, role: role, label: 'w1', dockingApi: api),
      ),
    ),
  );
}

void main() {
  testWidgets('DOCKING panel is present on the XO (controller) window',
      (tester) async {
    await tester.pumpWidget(_sidebar(Role.controller));
    await tester.pump(const Duration(milliseconds: 100));
    expect(find.byType(DockingPanel), findsOneWidget);
    expect(find.text('> DOCKING'), findsOneWidget);
    expect(tester.takeException(), isNull);
  });

  testWidgets('DOCKING panel is absent on a crew (worker) window',
      (tester) async {
    await tester.pumpWidget(_sidebar(Role.worker));
    await tester.pump(const Duration(milliseconds: 100));
    expect(find.byType(DockingPanel), findsNothing);
    expect(find.text('> DOCKING'), findsNothing);
  });

  testWidgets('with no pairing api, MINT is disabled and a note is shown',
      (tester) async {
    await tester.pumpWidget(_sidebar(Role.controller, api: null));
    await tester.pump(const Duration(milliseconds: 100));
    // The scaffold section shows but minting is not offered yet.
    expect(find.textContaining('pairing not available yet'), findsOneWidget);
    expect(find.byKey(const ValueKey('docking-mint')), findsNothing);
  });
}
