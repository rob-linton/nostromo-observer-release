// OP-4 term-surface verification: the shared NostromoTokens theme seam (#313)
// APPLIES through Flutter's real ThemeData machinery — selecting a skin makes
// Theme.of(context).extension<NostromoTokens>() resolve to that skin's tokens,
// LCARS is registered alongside crt/light/dark, and applying any skin never
// errors.
//
// Deliberately tests the MECHANISM, not exact pixels: assertions compare the
// applied extension's VALUES to NostromoTokens.of(skin) (the live source of
// truth), so a cosmetic value tweak the operator may still request does NOT
// break this test. (Byte-exact palette guards live in nostromo_tokens_test.dart,
// whose job is the zero-visual-change contract — a different concern.)
//
// We pumpAndSettle so MaterialApp's AnimatedTheme finishes any skin transition
// before reading — mid-transition the extension is a lerped blend, at rest it is
// the selected skin. Wire values controller/worker are untouched (display-only).
import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:term/src/ui/theme/nostromo_tokens.dart';

/// Build MaterialApp the way TermApp does — ThemeData.dark carrying the active
/// skin's NostromoTokens as a ThemeExtension, under the skin listenable — and
/// hand back what a real widget resolves via Theme.of(context), fully settled.
Future<NostromoTokens?> _resolveApplied(WidgetTester tester) async {
  NostromoTokens? applied;
  await tester.pumpWidget(
    ValueListenableBuilder<NostromoSkin>(
      valueListenable: nostromoSkinListenable,
      builder: (context, skin, _) => MaterialApp(
        debugShowCheckedModeBanner: false,
        theme: ThemeData.dark(useMaterial3: true)
            .copyWith(extensions: [nostromoTokens]),
        home: Builder(
          builder: (ctx) {
            applied = Theme.of(ctx).extension<NostromoTokens>();
            return const SizedBox.shrink();
          },
        ),
      ),
    ),
  );
  await tester.pumpAndSettle(); // let AnimatedTheme finish; re-reads at rest
  return applied;
}

/// Assert the applied extension carries the SELECTED skin's palette (by value,
/// robust to lerp-copies and to future cosmetic value tweaks).
void _expectSkinApplied(NostromoTokens? applied, NostromoSkin skin,
    {String? reason}) {
  final want = NostromoTokens.of(skin);
  expect(applied, isNotNull, reason: reason);
  expect(applied!.ground, want.ground, reason: reason);
  expect(applied.accent1, want.accent1, reason: reason);
  expect(applied.accent2, want.accent2, reason: reason);
  expect(applied.ok, want.ok, reason: reason);
  expect(applied.crit, want.crit, reason: reason);
  expect(applied.railXo, want.railXo, reason: reason);
  expect(applied.railCrew, want.railCrew, reason: reason);
  expect(applied.fxScanlines, want.fxScanlines, reason: reason);
  expect(applied.fontDisplay, want.fontDisplay, reason: reason);
}

void main() {
  tearDown(() => setNostromoSkin(NostromoSkin.crt)); // never leak skin

  testWidgets('selecting LCARS applies the LCARS palette through ThemeData',
      (tester) async {
    setNostromoSkin(NostromoSkin.lcars);
    final applied = await _resolveApplied(tester);

    // Applied without error, and it is the LCARS skin's palette…
    _expectSkinApplied(applied, NostromoSkin.lcars);
    // …genuinely LCARS, not the CRT default (structural, not pixel-exact):
    expect(applied!.fxScanlines, isFalse); // LCARS drops the CRT overlay
    expect(applied.ground, isNot(NostromoTokens.crt.ground));
    expect(applied.fontDisplay, 'Antonio');
    expect(tester.takeException(), isNull);
  });

  testWidgets('LCARS is registered alongside crt / dark / light and each applies',
      (tester) async {
    // Registered: the enum carries all four skins.
    expect(
        NostromoSkin.values,
        containsAll(<NostromoSkin>[
          NostromoSkin.crt,
          NostromoSkin.lcars,
          NostromoSkin.dark,
          NostromoSkin.light,
        ]));

    // Each selectable skin applies through ThemeData to its own palette,
    // without error.
    for (final skin in NostromoSkin.values) {
      setNostromoSkin(skin);
      final applied = await _resolveApplied(tester);
      _expectSkinApplied(applied, skin, reason: '${skin.id} applied wrong');
      expect(tester.takeException(), isNull,
          reason: '${skin.id} threw while applying');
    }
  });

  testWidgets('a live skin swap re-applies the palette without relaunch',
      (tester) async {
    setNostromoSkin(NostromoSkin.crt);
    _expectSkinApplied(await _resolveApplied(tester), NostromoSkin.crt);

    // Flip the shared listenable (what ⌘Y / Ctrl+Shift+Y does) and re-read the
    // SAME app root — it rebuilds MaterialApp with the new tokens.
    setNostromoSkin(NostromoSkin.lcars);
    _expectSkinApplied(await _resolveApplied(tester), NostromoSkin.lcars);
    expect(tester.takeException(), isNull);
  });

  testWidgets('selecting by string id (settings / OBSERVER_TERM_THEME) applies',
      (tester) async {
    final chosen = NostromoSkinId.fromId('lcars');
    expect(chosen, NostromoSkin.lcars);
    setNostromoSkin(chosen!);
    _expectSkinApplied(await _resolveApplied(tester), NostromoSkin.lcars);
  });
}
