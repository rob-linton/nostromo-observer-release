// S3.6 bootstrap — the first native integration test for the term.
//
// It proves three things end to end, on the real Flutter engine:
//   1. the integration_test harness runs on this host (Linux needs a display —
//      run under DISPLAY or xvfb-run, see integration_test/README.md);
//   2. a real BrokerClient registers over real HTTP against a fake broker and
//      opens its WebSocket (reaching the `connected` state);
//   3. the byte string it puts on the wire for `role` is the FROZEN value
//      (`worker` / `controller`), not the XO/CREW display word — a live,
//      over-the-wire companion to the pure-Dart pin test (test/role_wire_test).
//
// Run each integration_test file in its OWN `flutter test` invocation (a second
// app relaunch in the same run flakes — see the README).
import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:integration_test/integration_test.dart';
import 'package:term/src/broker_client.dart';

import 'fake_broker.dart';

void main() {
  if (!const bool.fromEnvironment('NOSTROMO_LIVE_OPT_IN')) return;
  IntegrationTestWidgetsFlutterBinding.ensureInitialized();

  Future<Map<String, dynamic>> registerAndCapture(
    WidgetTester tester,
    Role role,
  ) async {
    final broker = await FakeBroker.start();
    addTearDown(broker.stop);

    // Pump a real frame so the engine + display path are genuinely exercised
    // (this is the part that needs a display on Linux).
    await tester.pumpWidget(
      const MaterialApp(home: Scaffold(body: Center(child: Text('term-e2e')))),
    );
    expect(find.text('term-e2e'), findsOneWidget);

    final client = BrokerClient(
      baseUrl: broker.baseUrl,
      token: 'test-token',
      label: 'e2e',
      cwd: '/tmp/e2e',
      role: role,
      cols: 80,
      rows: 24,
    );
    addTearDown(client.close);

    final connected = client.state
        .firstWhere((s) => s != BrokerConnectionState.offline)
        .timeout(const Duration(seconds: 5));

    final ok = await client.register();
    expect(ok, isTrue, reason: 'register() must succeed against the fake broker');
    expect(client.paneId, isNotNull);

    // Give the WS a moment to connect; the client flips to `connected`.
    await tester.pump(const Duration(milliseconds: 100));
    expect(await connected, BrokerConnectionState.connected);

    expect(broker.registerBodies, hasLength(1));
    return broker.registerBodies.single;
  }

  testWidgets('a worker pane registers with the frozen wire role `worker`',
      (tester) async {
    final body = await registerAndCapture(tester, Role.worker);
    expect(body['role'], 'worker');
    expect(body['label'], 'e2e');
    expect(body['headless'], false);
  });

  testWidgets('an XO pane registers with the frozen wire role `controller`',
      (tester) async {
    final body = await registerAndCapture(tester, Role.controller);
    expect(body['role'], 'controller');
  });
}
