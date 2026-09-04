// S3.6 — the DOCKING panel flow end to end against a fake broker (S3.5's real
// broker/codec wiring is held on w1/w2's seams). Drives the §9.7 state machine:
// idle → MINT → key visible (code + QR + phrase) → collapse → REVEAL → REVOKE a
// paired console.
//
// Run in its own invocation (see integration_test/README.md).
import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:integration_test/integration_test.dart';
import 'package:term/src/docking.dart';
import 'package:term/src/ui/docking_panel.dart';

void main() {
  if (!const bool.fromEnvironment('NOSTROMO_LIVE_OPT_IN')) return;
  IntegrationTestWidgetsFlutterBinding.ensureInitialized();

  testWidgets('mint → visible → collapse → REVOKE against a fake broker',
      (tester) async {
    final api = FakeDockingApi(consoles: const [
      DockingConsole(
        clientId: 'c1',
        label: 'laptop',
        scope: DockingScope.control,
        lastIp: '192.0.2.105',
      ),
    ]);

    await tester.pumpWidget(MaterialApp(
      home: Scaffold(
        body: SizedBox(
          width: 360,
          height: 820,
          child: DockingPanel(
            api: api,
            // Short so the 60 s collapse is exercised quickly.
            revealDuration: const Duration(milliseconds: 300),
            // Deterministic — no background poll during the scripted flow.
            refreshInterval: Duration.zero,
          ),
        ),
      ),
    ));
    // Let initState._refresh() resolve.
    await tester.pump();
    await tester.pump(const Duration(milliseconds: 50));

    // idle: MINT offered, no code, the pre-existing paired console listed.
    expect(find.byKey(const ValueKey('docking-mint')), findsOneWidget);
    expect(find.byKey(const ValueKey('docking-code')), findsNothing);
    expect(find.byKey(const ValueKey('revoke-c1')), findsOneWidget);

    // MINT → visible: the hyphenated code and its QR appear.
    await tester.tap(find.byKey(const ValueKey('docking-mint')));
    await tester.pump(); // kick the async mint
    await tester.pump(const Duration(milliseconds: 60)); // resolve + rebuild
    expect(find.byKey(const ValueKey('docking-code')), findsOneWidget);
    expect(find.byKey(const ValueKey('docking-qr')), findsOneWidget);

    // After revealDuration the code collapses to the fingerprint phrase.
    await tester.pump(const Duration(milliseconds: 600));
    expect(find.byKey(const ValueKey('docking-code')), findsNothing);
    expect(find.byKey(const ValueKey('docking-reveal')), findsOneWidget);

    // REVEAL brings the code back.
    await tester.tap(find.byKey(const ValueKey('docking-reveal')));
    await tester.pump();
    expect(find.byKey(const ValueKey('docking-code')), findsOneWidget);

    // REVOKE the paired console — it disappears from the list.
    await tester.tap(find.byKey(const ValueKey('revoke-c1')));
    await tester.pump(); // kick the async revoke
    await tester.pump(const Duration(milliseconds: 60)); // resolve + refresh
    expect(find.byKey(const ValueKey('revoke-c1')), findsNothing);
  });
}
