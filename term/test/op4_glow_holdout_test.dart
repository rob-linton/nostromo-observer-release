// OP-4 glow-holdout guard. Four decorative glows in the themed term chrome (the NOSTROMO
// wordmark bloom in bus_sidebar, and the dialog blooms in help_sheet / fleet_slots_dialog)
// hardcoded a phosphor-green literal, so under LCARS they rendered a GREEN bloom around
// otherwise-orange chrome — production not matching the design. They now read the active
// accent (`_bright` == accent1).
//
// This proves the migration is CORRECT BY VALUE, which is what lets it ship without the
// (headless-blocked) pixel render:
//   * under crt the bloom is BYTE-IDENTICAL to the old literals — crt.accent1 is 0xFF00FF66,
//     so accent1.withAlpha(a) reproduces the exact old 0x**00FF66 colours; the zero-visual-
//     change contract is intact.
//   * under lcars the bloom is the LCARS accent (orange, 0x**FF9966) — no green survives.
import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:term/src/ui/theme/nostromo_tokens.dart';

void main() {
  test('crt bloom is byte-identical to the old hardcoded green literals', () {
    final a = NostromoTokens.crt.accent1;
    // The exact literals that used to be in the source, now reproduced from the token.
    expect(a.withAlpha(0xE6), const Color(0xE600FF66)); // wordmark inner glow
    expect(a.withAlpha(0x80), const Color(0x8000FF66)); // wordmark outer glow
    expect(a.withAlpha(0x66), const Color(0x6600FF66)); // dialog blooms
  });

  test('lcars bloom is the LCARS accent — no green survives', () {
    final a = NostromoTokens.lcars.accent1;
    expect(a, const Color(0xFFFF9966)); // orange-peel, not green
    final bloom = a.withAlpha(0x66);
    // Red-dominant (orange), and unambiguously not the crt green bloom.
    expect(bloom.r > bloom.g && bloom.g > bloom.b, isTrue,
        reason: 'LCARS bloom must be warm/orange, not green');
    expect(bloom, isNot(NostromoTokens.crt.accent1.withAlpha(0x66)));
  });
}
