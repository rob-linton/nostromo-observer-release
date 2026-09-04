// S3.6 — comprehensive coverage of the DOCKING panel's remaining §9.7 states and
// controls: the mint-refused error copy (the broker's verbatim .env fix), COPY
// ("will not be shown again"), the VIEW/CONTROL scope toggle, the UNUSED-CODES
// REVOKE, and the PAIRED-CONSOLES REVOKE / RENEW / control-window. These are
// deterministic widget tests (no real broker); the timed collapse is covered by
// integration_test/docking_flow_test.dart.
import 'package:flutter/material.dart';
import 'package:flutter/services.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:term/src/docking.dart';
import 'package:term/src/ui/docking_panel.dart';

// A short reveal so a minted code collapses (and its ticker cancels) before the
// test ends — leaving no pending timers.
Widget _panel(DockingApi api) => MaterialApp(
      home: Scaffold(
        body: SizedBox(
          width: 360,
          height: 820,
          child: DockingPanel(
            api: api,
            revealDuration: const Duration(milliseconds: 100),
            refreshInterval: Duration.zero, // deterministic; no background poll
          ),
        ),
      ),
    );

// Let a minted code's reveal timer fire so no periodic ticker is left pending.
Future<void> _settleCollapse(WidgetTester tester) async {
  await tester.pump(const Duration(milliseconds: 150));
}

void main() {
  // Swallow the Clipboard.setData platform call so COPY doesn't raise.
  setUp(() {
    TestWidgetsFlutterBinding.ensureInitialized();
    TestDefaultBinaryMessengerBinding.instance.defaultBinaryMessenger
        .setMockMethodCallHandler(SystemChannels.platform, (call) async => null);
  });
  tearDown(() {
    TestDefaultBinaryMessengerBinding.instance.defaultBinaryMessenger
        .setMockMethodCallHandler(SystemChannels.platform, null);
  });

  testWidgets('a refused mint shows the broker\'s verbatim .env fix', (tester) async {
    final api = FakeDockingApi()
      ..failMintWith = const DockingError(
        'bridge is on loopback — cannot mint',
        envFix: 'BRIDGE_BIND=192.0.2.101:8922\nBRIDGE_PASS=…',
      );
    await tester.pumpWidget(_panel(api));
    await tester.pump(const Duration(milliseconds: 20));

    await tester.tap(find.byKey(const ValueKey('docking-mint')));
    await tester.pump(); // kick async mint
    await tester.pump(const Duration(milliseconds: 40)); // resolve + rebuild

    expect(find.byKey(const ValueKey('docking-error')), findsOneWidget);
    expect(find.textContaining('cannot mint'), findsOneWidget);
    // The .env fix is shown verbatim, not paraphrased.
    expect(find.textContaining('BRIDGE_BIND=192.0.2.101:8922'), findsOneWidget);
    // No code was shown.
    expect(find.byKey(const ValueKey('docking-code')), findsNothing);
  });

  testWidgets('COPY marks the code copied and warns it won\'t be shown again',
      (tester) async {
    final api = FakeDockingApi();
    await tester.pumpWidget(_panel(api));
    await tester.pump(const Duration(milliseconds: 20));

    await tester.tap(find.byKey(const ValueKey('docking-mint')));
    await tester.pump();
    await tester.pump(const Duration(milliseconds: 40));
    expect(find.byKey(const ValueKey('docking-code')), findsOneWidget);

    await tester.tap(find.byKey(const ValueKey('docking-copy')));
    await tester.pump();
    expect(find.text('COPIED'), findsOneWidget);
    expect(find.textContaining('will not be shown again'), findsOneWidget);

    await _settleCollapse(tester);
  });

  testWidgets('the VIEW/CONTROL scope toggle flips and mints the chosen scope',
      (tester) async {
    final api = FakeDockingApi();
    await tester.pumpWidget(_panel(api));
    await tester.pump(const Duration(milliseconds: 20));

    // Default is CONTROL.
    expect(find.widgetWithText(GestureDetector, 'CONTROL'), findsOneWidget);
    await tester.tap(find.byKey(const ValueKey('docking-scope')));
    await tester.pump();
    expect(find.widgetWithText(GestureDetector, 'VIEW'), findsOneWidget);

    await tester.tap(find.byKey(const ValueKey('docking-mint')));
    await tester.pump();
    await tester.pump(const Duration(milliseconds: 40));
    // The minted code and the listed key both carry the VIEW scope.
    expect(find.textContaining('scope VIEW'), findsOneWidget);

    await _settleCollapse(tester);
  });

  testWidgets('minting lists an UNUSED CODE that REVOKE removes', (tester) async {
    final api = FakeDockingApi();
    await tester.pumpWidget(_panel(api));
    await tester.pump(const Duration(milliseconds: 20));

    await tester.tap(find.byKey(const ValueKey('docking-mint')));
    await tester.pump();
    await tester.pump(const Duration(milliseconds: 40));
    await _settleCollapse(tester);

    // The fake mints kid-1; it appears under UNUSED CODES with a REVOKE.
    final revokeKey = find.byKey(const ValueKey('revoke-key-kid-1'));
    expect(revokeKey, findsOneWidget);
    await tester.tap(revokeKey);
    await tester.pump();
    await tester.pump(const Duration(milliseconds: 40));
    expect(find.byKey(const ValueKey('revoke-key-kid-1')), findsNothing);
  });

  testWidgets('a paired console offers RENEW / control-window / REVOKE',
      (tester) async {
    final api = FakeDockingApi(consoles: const [
      DockingConsole(
        clientId: 'c9',
        label: 'phone',
        scope: DockingScope.control,
        lastIp: '192.0.2.7',
      ),
    ]);
    await tester.pumpWidget(_panel(api));
    await tester.pump(const Duration(milliseconds: 20));

    expect(find.textContaining('phone · 192.0.2.7 · CONTROL'), findsOneWidget);
    expect(find.byKey(const ValueKey('renew-c9')), findsOneWidget);
    expect(find.byKey(const ValueKey('window-c9')), findsOneWidget);

    // RENEW and control-window must not throw (no-op / set on the fake).
    await tester.tap(find.byKey(const ValueKey('renew-c9')));
    await tester.pump(const Duration(milliseconds: 20));
    await tester.tap(find.byKey(const ValueKey('window-c9')));
    await tester.pump(const Duration(milliseconds: 20));
    expect(tester.takeException(), isNull);

    // REVOKE removes it.
    await tester.tap(find.byKey(const ValueKey('revoke-c9')));
    await tester.pump();
    await tester.pump(const Duration(milliseconds: 40));
    expect(find.byKey(const ValueKey('revoke-c9')), findsNothing);
  });

  testWidgets('a mint made OUTSIDE the panel (CLI) raises the mint alert',
      (tester) async {
    final api = FakeDockingApi();
    await tester.pumpWidget(MaterialApp(
      home: Scaffold(
        body: SizedBox(
          width: 360,
          height: 820,
          child: DockingPanel(
            api: api,
            revealDuration: const Duration(milliseconds: 100),
            // A live poll so an external mint is detected.
            refreshInterval: const Duration(milliseconds: 50),
          ),
        ),
      ),
    ));
    // Baseline refresh: no keys yet, no alert.
    await tester.pump(const Duration(milliseconds: 80));
    expect(find.byKey(const ValueKey('docking-external-mint')), findsNothing);

    // Someone mints via the CLI (`nostromo-dock.sh`) — the panel did NOT do it.
    await api.mint(scope: DockingScope.view, validity: const Duration(minutes: 10));

    // The next poll picks up the unfamiliar kid and raises the alert.
    await tester.pump(const Duration(milliseconds: 80));
    expect(find.byKey(const ValueKey('docking-external-mint')), findsOneWidget);

    // Dispose to cancel the poll timer (no pending timer at test end).
    await tester.pumpWidget(const SizedBox());
  });
}
