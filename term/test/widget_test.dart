import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:term/main.dart';
import 'package:term/src/auth.dart';
import 'package:term/src/review_config.dart';

void main() {
  test('the default build has no broker or agent capability', () async {
    expect(brokerEnabled, isFalse);
    expect(agentsEnabled, isFalse);
    expect(await BrokerAuth.readToken(), isNull);
    expect(await BrokerAuth.readMintToken(), isNull);
    expect(BrokerAuth.tokenPathHint(), endsWith('/.observer-term-review/token'));
  });

  testWidgets('the default launch screen stays offline', (tester) async {
    await tester.pumpWidget(const TermApp());
    await tester.pump();
    expect(find.text('Preview console'), findsOneWidget);
    expect(find.text('Start live XO'), findsNothing);
    expect(find.text('Open console'), findsNothing);
    await tester.tap(find.text('Preview console'));
    await tester.pump();
    await tester.pump(const Duration(milliseconds: 500));
    expect(find.byType(TerminalScreen), findsOneWidget);
    expect(find.textContaining('calendar', findRichText: true), findsWidgets);
    await tester.pumpWidget(const SizedBox());
    await tester.pump(const Duration(seconds: 1));
  });
}
