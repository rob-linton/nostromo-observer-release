// Zero-visual-change guard for the NOSTROMO theme-token seam (OP-4 PR-1).
//
// The whole point of PR-1 is that lifting the scattered hardcoded palette into
// NostromoTokens changes NOTHING on screen: the `crt` skin must carry the term's
// EXACT prior hexes, and lcars/dark/light are placeholders equal to crt so no
// skin renders differently yet. This test pins those values so a future edit
// can't silently restyle CRT (the manual "before/after identical" check, now
// codified — test-both-halves doctrine).
import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:term/src/ui/theme/nostromo_tokens.dart';

void main() {
  group('NostromoTokens.crt carries the term\'s exact prior hexes', () {
    const t = NostromoTokens.crt;

    test('semantic colours == the old file-local palette consts', () {
      expect(t.ground, const Color(0xFF02160A), reason: 'was _bg');
      expect(t.accent1, const Color(0xFF00FF66), reason: 'was _bright');
      expect(t.text, const Color(0xFF33CC55), reason: 'was _base');
      expect(t.textDim, const Color(0xFF1E7A38), reason: 'was _dim');
      expect(t.warn, const Color(0xFFE5C100), reason: 'was _amber');
      expect(t.accent2, const Color(0xFF9CFFB8), reason: 'was _ackFlash');
      expect(t.crit, const Color(0xFFFF5C5C), reason: 'was _red');
      expect(t.panel, const Color(0xFF041F0E), reason: 'was help_sheet _panel');
    });

    test('role rail hues == the old _borderColor() values (display-only)', () {
      expect(t.railCrew, const Color(0xFF3a6ea5), reason: 'worker border');
      expect(t.railXo, const Color(0xFFc05e0e), reason: 'controller border');
      expect(t.railColor(isController: true), t.railXo);
      expect(t.railColor(isController: false), t.railCrew);
    });

    test('CRT shows the scanline overlay', () {
      expect(t.fxScanlines, isTrue);
    });

    test('terminal palette == the old _termTheme (spot-check every kind)', () {
      final term = t.terminal;
      expect(term.foreground, const Color(0xFFFFFFFF)); // bumped to pure white
      expect(term.background, const Color(0xFF000000));
      expect(term.cursor, const Color(0xAAAEAFAD));
      expect(term.green, const Color(0xFF0DBC79));
      expect(term.brightBlack, const Color(0xFF999999)); // bumped for readability
      expect(term.searchHitBackgroundCurrent, const Color(0xFF31FF26));
    });
  });

  group('LCARS skin values (OP-4 PR-2 — approved palette)', () {
    const l = NostromoTokens.lcars;
    test('lcars is a distinct skin, not the crt placeholder', () {
      expect(NostromoTokens.lcars, isNot(same(NostromoTokens.crt)));
    });
    test('the approved LCARS palette (spec foundations + status hues)', () {
      expect(l.ground, const Color(0xFF000000)); // pure black, full-bleed
      expect(l.accent1, const Color(0xFFFF9966)); // orange-peel (active/brand)
      expect(l.accent2, const Color(0xFFCC99CC)); // lilac
      expect(l.accent3, const Color(0xFFFFCC66)); // golden-tanoi
      expect(l.ok, const Color(0xFF99CCFF)); // anakiwa — online (NO green)
      expect(l.warn, const Color(0xFFFFCC66)); // gold — stale
      expect(l.crit, const Color(0xFFCC6666)); // red-damask — alert
      expect(l.offline, const Color(0xFF5A5A6E)); // grey-violet — dark
      expect(l.text, const Color(0xFFF2E6D8)); // warm near-white
      expect(l.onAccent, const Color(0xFF000000)); // black-on-pill (authentic)
    });
    test('LCARS structure/type: no scanlines, Antonio, role rails', () {
      expect(l.fxScanlines, isFalse);
      expect(l.fontDisplay, 'Antonio');
      expect(l.railXo, const Color(0xFFFF9966)); // XO orange
      expect(l.railCrew, const Color(0xFF3366CC)); // Crew mariner blue
    });
    test('LCARS terminal stays legible (warm fg, black bg, near-standard ANSI)',
        () {
      expect(l.terminal.background, const Color(0xFF000000));
      expect(l.terminal.foreground, const Color(0xFFF6E7C8));
      expect(l.terminal.red, const Color(0xFFCD3131)); // standard ANSI kept
    });
  });

  group('skin resolution + live swap', () {
    test('dark / light are still placeholders equal to crt', () {
      expect(NostromoTokens.dark, same(NostromoTokens.crt));
      expect(NostromoTokens.light, same(NostromoTokens.crt));
    });

    test('of() maps each skin to its instance', () {
      expect(NostromoTokens.of(NostromoSkin.crt), same(NostromoTokens.crt));
      expect(NostromoTokens.of(NostromoSkin.lcars), same(NostromoTokens.lcars));
      expect(NostromoTokens.of(NostromoSkin.dark), same(NostromoTokens.dark));
      expect(NostromoTokens.of(NostromoSkin.light), same(NostromoTokens.light));
    });

    test('the default active skin is crt', () {
      expect(nostromoSkin, NostromoSkin.crt);
      expect(nostromoTokens, same(NostromoTokens.crt));
    });

    test('setNostromoSkin swaps active tokens + fires the listenable', () {
      setNostromoSkin(NostromoSkin.crt);
      var fired = 0;
      void listener() => fired++;
      nostromoSkinListenable.addListener(listener);
      setNostromoSkin(NostromoSkin.lcars);
      expect(nostromoSkin, NostromoSkin.lcars);
      expect(nostromoTokens, same(NostromoTokens.lcars));
      expect(fired, greaterThanOrEqualTo(1));
      nostromoSkinListenable.removeListener(listener);
      setNostromoSkin(NostromoSkin.crt); // restore for other tests
    });

    test('cycleNostromoSkin toggles crt <-> lcars', () {
      setNostromoSkin(NostromoSkin.crt);
      expect(cycleNostromoSkin(), NostromoSkin.lcars);
      expect(nostromoSkin, NostromoSkin.lcars);
      expect(cycleNostromoSkin(), NostromoSkin.crt);
      expect(nostromoSkin, NostromoSkin.crt);
    });
  });

  group('skin id round-trips (shared with the web [data-theme] + env)', () {
    test('id <-> fromId', () {
      for (final s in NostromoSkin.values) {
        expect(NostromoSkinId.fromId(s.id), s);
      }
      expect(NostromoSkin.crt.id, 'crt');
      expect(NostromoSkin.lcars.id, 'lcars');
      expect(NostromoSkinId.fromId('CRT'), NostromoSkin.crt); // case-insensitive
      expect(NostromoSkinId.fromId('nope'), isNull);
      expect(NostromoSkinId.fromId(null), isNull);
    });
  });

  group('ThemeExtension plumbing', () {
    test('copyWith overrides one field only', () {
      final t2 = NostromoTokens.crt.copyWith(ground: const Color(0xFF010203));
      expect(t2.ground, const Color(0xFF010203));
      expect(t2.accent1, NostromoTokens.crt.accent1); // untouched
    });

    test('lerp of crt->crt is a no-op on colours', () {
      final mid = NostromoTokens.crt.lerp(NostromoTokens.crt, 0.5);
      expect(mid.ground, NostromoTokens.crt.ground);
      expect(mid.accent1, NostromoTokens.crt.accent1);
    });
  });
}
