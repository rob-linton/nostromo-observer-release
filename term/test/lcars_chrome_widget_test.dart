// LCARS chrome render guard (OP-4 PR-2). Proves the LCARS pane frame builds
// full-bleed under the lcars skin and that the role rails use distinct hues.
// The CRT skin's "renders identically" evidence is the rest of the suite: every
// existing widget test runs under the default crt skin and passes unchanged,
// and nostromo_tokens_test pins the crt token values byte-for-byte.
import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:term/src/ui/theme/nostromo_tokens.dart';
import 'package:term/src/ui/theme/lcars_chrome.dart';

Widget _host({required bool isController}) => MaterialApp(
      theme: ThemeData.dark(useMaterial3: true)
          .copyWith(extensions: [nostromoTokens]),
      home: Scaffold(
        body: LcarsPaneScaffold(
          isController: isController,
          callsign: isController ? 'DALLAS' : 'RIPLEY',
          subtitle: isController ? 'XO' : 'CREW',
          directive: 'hold the line',
          statusLabel: 'ONLINE',
          statusColor: NostromoTokens.lcars.ok,
          held: false,
          hints: const [
            LcarsRailItem('C-S-T', 'new term'),
            LcarsRailItem('C-S-Y', 'skin'),
          ],
          content: const ColoredBox(color: Colors.black, child: SizedBox.expand()),
        ),
      ),
    );

void main() {
  setUp(() => setNostromoSkin(NostromoSkin.lcars));
  tearDown(() => setNostromoSkin(NostromoSkin.crt));

  testWidgets('LcarsPaneScaffold renders full-bleed with no exceptions',
      (tester) async {
    await tester.pumpWidget(_host(isController: true));
    await tester.pump();
    expect(tester.takeException(), isNull);

    // Full-bleed: the frame fills the whole pane (no dead black margins).
    expect(tester.getSize(find.byType(LcarsPaneScaffold)),
        tester.getSize(find.byType(Scaffold)));

    // Callsign in the sweep + an uppercased rail pill + the directive present.
    expect(find.text('DALLAS'), findsOneWidget);
    expect(find.text('NEW TERM'), findsWidgets);
    expect(find.text('hold the line'), findsOneWidget);
    expect(find.byType(LcarsPillButton), findsWidgets);
  });

  testWidgets('XO and Crew panes use distinct role rail hues (display-only)',
      (tester) async {
    // XO → orange; Crew → mariner blue. Wire values are untouched by this.
    expect(NostromoTokens.lcars.railColor(isController: true),
        const Color(0xFFFF9966));
    expect(NostromoTokens.lcars.railColor(isController: false),
        const Color(0xFF3366CC));

    await tester.pumpWidget(_host(isController: false));
    await tester.pump();
    expect(tester.takeException(), isNull);
    expect(find.text('RIPLEY'), findsOneWidget);
  });
}
