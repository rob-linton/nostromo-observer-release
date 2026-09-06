/// NOSTROMO term theme tokens — the shared, swappable semantic token contract
/// (OP-4 LCARS lane, PR-1: the zero-visual-change foundation).
///
/// This is the Flutter half of ONE cross-surface contract also implemented as
/// CSS custom properties in the flag-bridge web console. The **field names are
/// authoritative** and come verbatim from the design spec foundations
/// (`PLANS/nostromo-flag-bridge/design/lcars-design-spec.json` → designs[0]),
/// so `web token name == Dart field name` and a theme swap means the same thing
/// on both surfaces. See `PLANS/nostromo-flag-bridge/design/term-lcars-recon.md`.
///
/// ── PR-1 scope (zero-visual-change) ──────────────────────────────────────
/// The `crt` instance carries the term's **exact current hexes** — NOT the
/// spec's idealized "authentic CRT" palette (#8DFFB4 phosphor / #060A07 ground).
/// This is deliberate and follows the design critique's own rec: *"lift today's
/// exact hexes into the crt instance"* so the migration is a pure refactor with
/// byte-identical output. Unifying the term's greens with the web console's
/// idealized crt palette is a later, operator-visible restyle — NOT this PR.
///
/// `lcars` / `light` / `dark` are **placeholders equal to `crt`** for now, so
/// no skin can render differently until its own follow-up PR fills real values
/// (LCARS gated on operator sign-off). Wire values controller/worker are FROZEN;
/// `railXo` / `railCrew` are display-only role hues.
library;

import 'package:flutter/material.dart';
import 'package:xterm/xterm.dart';

/// The four skins the token contract can carry. Ordered per the spec.
enum NostromoSkin { lcars, crt, dark, light }

extension NostromoSkinId on NostromoSkin {
  /// Stable string id used in settings + the OBSERVER_TERM_THEME env + the web
  /// `[data-theme]` attribute. Kept identical across surfaces.
  String get id => switch (this) {
        NostromoSkin.lcars => 'lcars',
        NostromoSkin.crt => 'crt',
        NostromoSkin.dark => 'dark',
        NostromoSkin.light => 'light',
      };

  static NostromoSkin? fromId(String? s) {
    switch ((s ?? '').trim().toLowerCase()) {
      case 'lcars':
        return NostromoSkin.lcars;
      case 'crt':
        return NostromoSkin.crt;
      case 'dark':
        return NostromoSkin.dark;
      case 'light':
        return NostromoSkin.light;
      default:
        return null;
    }
  }
}

/// The immutable, swappable token set. One instance per skin; every chrome
/// widget reads its colours/structure from here instead of a hardcoded hex, so
/// a future skin swap re-themes the whole term from one place.
@immutable
class NostromoTokens extends ThemeExtension<NostromoTokens> {
  const NostromoTokens({
    // ── semantic colours (foundation contract — identical names on the web) ──
    required this.ground,
    required this.panel,
    required this.panel2,
    required this.frame,
    required this.accent1,
    required this.accent2,
    required this.accent3,
    required this.ok,
    required this.warn,
    required this.crit,
    required this.offline,
    required this.text,
    required this.textDim,
    required this.textFaint,
    required this.onAccent,
    // ── structural ──
    required this.radiusPill,
    required this.radiusPanel,
    required this.fontDisplay,
    required this.fontBody,
    required this.fontData,
    required this.fxScanlines,
    // ── term-only additions (not part of the shared web contract) ──
    required this.terminal,
    required this.railXo,
    required this.railCrew,
  });

  // Semantic colour contract (design spec foundations, designs[0]).
  final Color ground; // window void / all surface fills
  final Color panel; // lifted content block
  final Color panel2; // nested surface / input well
  final Color frame; // elbow/sweep bars (lcars) vs phosphor hairline (crt)
  final Color accent1; // primary / brand
  final Color accent2; // secondary
  final Color accent3; // tertiary / edge-glow
  final Color ok; // nominal / online
  final Color warn; // caution
  final Color crit; // alert
  final Color offline; // inactive / docked-not-up
  final Color text; // primary readable text
  final Color textDim; // secondary labels
  final Color textFaint; // tertiary / ghost
  final Color onAccent; // label colour ON a filled accent pill

  // Structural tokens (swap the shape, not just the colour).
  final double radiusPill;
  final double radiusPanel;
  final String fontDisplay; // headings / sweep bars / callsigns
  final String fontBody; // multi-line prose / chrome labels
  final String fontData; // tabular readouts + terminal chrome
  final bool fxScanlines; // CRT-only overlay gate (scanlines + bloom)

  // Term-only (the web renders the terminal via xterm THEMES[id], not a token).
  final TerminalTheme terminal; // the embedded xterm palette for this skin
  final Color railXo; // controller window border hue — DISPLAY ONLY (wire frozen)
  final Color railCrew; // worker window border hue — DISPLAY ONLY (wire frozen)

  /// Display-only role hue. `role` wire values (controller/worker) are frozen;
  /// this only selects a colour.
  Color railColor({required bool isController}) =>
      isController ? railXo : railCrew;

  @override
  NostromoTokens copyWith({
    Color? ground,
    Color? panel,
    Color? panel2,
    Color? frame,
    Color? accent1,
    Color? accent2,
    Color? accent3,
    Color? ok,
    Color? warn,
    Color? crit,
    Color? offline,
    Color? text,
    Color? textDim,
    Color? textFaint,
    Color? onAccent,
    double? radiusPill,
    double? radiusPanel,
    String? fontDisplay,
    String? fontBody,
    String? fontData,
    bool? fxScanlines,
    TerminalTheme? terminal,
    Color? railXo,
    Color? railCrew,
  }) {
    return NostromoTokens(
      ground: ground ?? this.ground,
      panel: panel ?? this.panel,
      panel2: panel2 ?? this.panel2,
      frame: frame ?? this.frame,
      accent1: accent1 ?? this.accent1,
      accent2: accent2 ?? this.accent2,
      accent3: accent3 ?? this.accent3,
      ok: ok ?? this.ok,
      warn: warn ?? this.warn,
      crit: crit ?? this.crit,
      offline: offline ?? this.offline,
      text: text ?? this.text,
      textDim: textDim ?? this.textDim,
      textFaint: textFaint ?? this.textFaint,
      onAccent: onAccent ?? this.onAccent,
      radiusPill: radiusPill ?? this.radiusPill,
      radiusPanel: radiusPanel ?? this.radiusPanel,
      fontDisplay: fontDisplay ?? this.fontDisplay,
      fontBody: fontBody ?? this.fontBody,
      fontData: fontData ?? this.fontData,
      fxScanlines: fxScanlines ?? this.fxScanlines,
      terminal: terminal ?? this.terminal,
      railXo: railXo ?? this.railXo,
      railCrew: railCrew ?? this.railCrew,
    );
  }

  @override
  NostromoTokens lerp(ThemeExtension<NostromoTokens>? other, double t) {
    if (other is! NostromoTokens) return this;
    Color c(Color a, Color b) => Color.lerp(a, b, t)!;
    double d(double a, double b) => a + (b - a) * t;
    final past = t < 0.5;
    return NostromoTokens(
      ground: c(ground, other.ground),
      panel: c(panel, other.panel),
      panel2: c(panel2, other.panel2),
      frame: c(frame, other.frame),
      accent1: c(accent1, other.accent1),
      accent2: c(accent2, other.accent2),
      accent3: c(accent3, other.accent3),
      ok: c(ok, other.ok),
      warn: c(warn, other.warn),
      crit: c(crit, other.crit),
      offline: c(offline, other.offline),
      text: c(text, other.text),
      textDim: c(textDim, other.textDim),
      textFaint: c(textFaint, other.textFaint),
      onAccent: c(onAccent, other.onAccent),
      radiusPill: d(radiusPill, other.radiusPill),
      radiusPanel: d(radiusPanel, other.radiusPanel),
      fontDisplay: past ? fontDisplay : other.fontDisplay,
      fontBody: past ? fontBody : other.fontBody,
      fontData: past ? fontData : other.fontData,
      fxScanlines: past ? fxScanlines : other.fxScanlines,
      terminal: past ? terminal : other.terminal, // discrete — no palette cross-fade
      railXo: c(railXo, other.railXo),
      railCrew: c(railCrew, other.railCrew),
    );
  }

  /// Resolve a skin to its token instance.
  static NostromoTokens of(NostromoSkin skin) => switch (skin) {
        NostromoSkin.crt => crt,
        NostromoSkin.lcars => lcars,
        NostromoSkin.dark => dark,
        NostromoSkin.light => light,
      };

  // ── CRT skin — the term's EXACT current values (zero-visual-change) ────────
  // Every field wired by a PR-1 use-site MUST equal today's hardcoded hex.
  // Unwired fields (panel2/frame/accent3/ok/offline/textFaint/onAccent) carry
  // sensible crt values but render nowhere yet; a later migration wires them.
  static const NostromoTokens crt = NostromoTokens(
    ground: Color(0xFF02160A), // was _bg  (bus_sidebar/help_sheet/activity/…)
    panel: Color(0xFF041F0E), // was help_sheet _panel
    panel2: Color(0xFF0E160F), // (unwired) crt nested surface
    frame: Color(0xFF276B41), // (unwired) crt lifted hairline
    accent1: Color(0xFF00FF66), // was _bright (primary / active / heading)
    accent2: Color(0xFF9CFFB8), // was _ackFlash (secondary bright / flash)
    accent3: Color(0xFF2FAE5F), // (unwired) crt edge-glow green
    ok: Color(0xFF39FF88), // (unwired) crt nominal
    warn: Color(0xFFE5C100), // was _amber
    crit: Color(0xFFFF5C5C), // was _red
    offline: Color(0xFF5A6B60), // (unwired) crt offline/dark
    text: Color(0xFF33CC55), // was _base (normal body phosphor)
    textDim: Color(0xFF1E7A38), // was _dim (rules / captions / secondary)
    textFaint: Color(0xFF3C5C47), // (unwired) crt tertiary
    onAccent: Color(0xFF03130A), // (unwired) dark-green label on a filled control
    radiusPill: 3,
    radiusPanel: 5,
    fontDisplay: 'Menlo', // current mono; fonts are not wired to widgets in PR-1
    fontBody: 'Menlo',
    fontData: 'Menlo',
    fxScanlines: true, // crt shows the scanline/bloom overlay
    terminal: _crtTerminalTheme,
    railXo: Color(0xFFc05e0e), // controller border (was _borderColor controller)
    railCrew: Color(0xFF3a6ea5), // worker border (was _borderColor worker)
  );

  // ── LCARS skin (OP-4 PR-2, operator-approved) ──────────────────────────────
  // Authentic TNG-LCARS: pure-black ground, warm okudagram palette. Status uses
  // distinct hue FAMILIES (LCARS has no green): ok/online = anakiwa blue,
  // accent1/active = orange, warn/stale = gold, offline/dark = grey-violet,
  // crit/alert = red-damask. Field names/values from the design-spec foundations
  // (lcars-design-spec.json designs[0]); rails per the operator directive (XO
  // orange, Crew mariner blue). Display font = Antonio (bundled, pubspec fonts:).
  static const NostromoTokens lcars = NostromoTokens(
    ground: Color(0xFF000000), // pure black void (authentic)
    panel: Color(0xFF111015), // lifted block
    panel2: Color(0xFF1C1B22), // nested surface / input well
    frame: Color(0xFFFF9966), // orange-peel — elbow/sweep bars
    accent1: Color(0xFFFF9966), // orange-peel — primary / active
    accent2: Color(0xFFCC99CC), // lilac — secondary
    accent3: Color(0xFFFFCC66), // golden-tanoi — tertiary / gold pills
    ok: Color(0xFF99CCFF), // anakiwa — online (NO green in LCARS)
    warn: Color(0xFFFFCC66), // gold — stale / caution
    crit: Color(0xFFCC6666), // red-damask — alert
    offline: Color(0xFF5A5A6E), // grey-violet — dark / inactive
    text: Color(0xFFF2E6D8), // warm near-white
    textDim: Color(0xFFC89B7B), // muted tanoi
    textFaint: Color(0xFF7A6B5C), // faint umber
    onAccent: Color(0xFF000000), // black label ON a filled pill (authentic)
    radiusPill: 999,
    radiusPanel: 14,
    fontDisplay: 'Antonio',
    fontBody: 'Antonio',
    fontData: 'Menlo', // tabular/mono chrome stays mono
    fxScanlines: false, // no CRT overlay under LCARS
    terminal: _lcarsTerminalTheme,
    railXo: Color(0xFFFF9966), // XO pane — orange/gold
    railCrew: Color(0xFF3366CC), // Crew pane — mariner blue
  );

  // dark / light stay placeholders == crt (their own follow-up PR fills them).
  static const NostromoTokens dark = crt;
  static const NostromoTokens light = crt;
}

/// The embedded xterm palette for the CRT skin — the term's current `_termTheme`
/// (VS-Code-derived, foreground bumped to pure white) lifted verbatim so the
/// terminal renders byte-identically. Other skins get their own in later PRs.
const TerminalTheme _crtTerminalTheme = TerminalTheme(
  cursor: Color(0xAAAEAFAD),
  selection: Color(0xAAAEAFAD),
  foreground: Color(0xFFFFFFFF),
  background: Color(0xFF000000),
  black: Color(0xFF000000),
  red: Color(0xFFCD3131),
  green: Color(0xFF0DBC79),
  yellow: Color(0xFFE5E510),
  blue: Color(0xFF2472C8),
  magenta: Color(0xFFBC3FBC),
  cyan: Color(0xFF11A8CD),
  white: Color(0xFFFFFFFF),
  brightBlack: Color(0xFF999999),
  brightRed: Color(0xFFF14C4C),
  brightGreen: Color(0xFF23D18B),
  brightYellow: Color(0xFFF5F543),
  brightBlue: Color(0xFF3B8EEA),
  brightMagenta: Color(0xFFD670D6),
  brightCyan: Color(0xFF29B8DB),
  brightWhite: Color(0xFFFFFFFF),
  searchHitBackground: Color(0xFFFFFF2B),
  searchHitBackgroundCurrent: Color(0xFF31FF26),
  searchHitForeground: Color(0xFF000000),
);

/// The embedded xterm palette for the LCARS skin — warm near-white on black with
/// an orange cursor, but the 16 ANSI colours stay NEAR-STANDARD so real tool
/// output keeps its legibility (design critique: theme only the chrome, never
/// re-skin the terminal content).
const TerminalTheme _lcarsTerminalTheme = TerminalTheme(
  cursor: Color(0xFFFF9933),
  selection: Color(0x66FF9966),
  foreground: Color(0xFFF6E7C8), // warm near-white default text
  background: Color(0xFF000000),
  black: Color(0xFF000000),
  red: Color(0xFFCD3131),
  green: Color(0xFF0DBC79),
  yellow: Color(0xFFE5E510),
  blue: Color(0xFF2472C8),
  magenta: Color(0xFFBC3FBC),
  cyan: Color(0xFF11A8CD),
  white: Color(0xFFF6E7C8),
  brightBlack: Color(0xFF999999),
  brightRed: Color(0xFFF14C4C),
  brightGreen: Color(0xFF23D18B),
  brightYellow: Color(0xFFF5F543),
  brightBlue: Color(0xFF3B8EEA),
  brightMagenta: Color(0xFFD670D6),
  brightCyan: Color(0xFF29B8DB),
  brightWhite: Color(0xFFFFFFFF),
  searchHitBackground: Color(0xFFFFCC66),
  searchHitBackgroundCurrent: Color(0xFFFF9933),
  searchHitForeground: Color(0xFF000000),
);

// ── Active-skin resolution ──────────────────────────────────────────────────
// A process-global holding the active skin's tokens. Default `crt`. Set once at
// startup from settings/env (see theme_settings.dart). File-local palette
// getters across the term read `nostromoTokens`, so this is the single seam a
// future picker flips. (A reactive rebuild-on-swap ValueNotifier is a follow-up
// PR — PR-1 resolves once at boot; default crt renders identically regardless.)
NostromoSkin _activeSkin = NostromoSkin.crt;
NostromoTokens _active = NostromoTokens.crt;

/// The active skin's tokens. Read this from chrome instead of a hardcoded hex.
NostromoTokens get nostromoTokens => _active;

/// The selected skin. Tracked separately from [nostromoTokens] so the identity
/// survives even while lcars/dark/light are placeholders equal to crt — a
/// picker/settings can correctly show "lcars selected" though it renders as crt.
NostromoSkin get nostromoSkin => _activeSkin;

/// Fires on every skin change so the app can rebuild MaterialApp with the new
/// tokens (a live swap re-themes the whole window without relaunch). The chrome
/// reads the [nostromoTokens] global, so a top-level rebuild re-resolves it.
final ValueNotifier<NostromoSkin> nostromoSkinListenable =
    ValueNotifier<NostromoSkin>(NostromoSkin.crt);

/// Set the active skin (startup + live swap).
void setNostromoSkin(NostromoSkin skin) {
  _activeSkin = skin;
  _active = NostromoTokens.of(skin);
  if (nostromoSkinListenable.value != skin) {
    nostromoSkinListenable.value = skin;
  }
}

/// Toggle the two shipped skins (crt ↔ lcars). dark/light join the cycle when
/// their own PR fills real values; today they render as crt and are reachable
/// via the OBSERVER_TERM_THEME env / persisted setting.
NostromoSkin cycleNostromoSkin() {
  final next =
      _activeSkin == NostromoSkin.lcars ? NostromoSkin.crt : NostromoSkin.lcars;
  setNostromoSkin(next);
  return next;
}
