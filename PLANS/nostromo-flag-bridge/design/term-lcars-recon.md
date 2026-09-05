# Term LCARS retheming — code recon & theme-token seam

> **Lane:** OP-4 (LCARS theme across all surfaces), the **Flutter term** half — XO (`role=controller`) + Crew (`role=worker`) windows + launch screen.
> **Type:** RECON (read-only; no code edits, no build). Maps the *existing* CRT-green theming surface so the build lane has a precise file:line map and a token seam to build against.
> **Reconciles with:** the authoritative design-Workflow spec at `PLANS/nostromo-flag-bridge/design/lcars-design-spec.json` (the `NostromoTheme` token contract, per-surface LCARS layouts, and critique). This doc maps the **code the spec will build on**; the spec owns the LCARS *look*, this owns the *code map + seam*.
> **Wire freeze:** `controller` / `worker` wire values are **untouched** — this is purely a display-layer change. `role` only selects a display hue (`railXo` vs `railCrew`).
> **Generated:** 2026-09-06 · 217 theming citations, each confirmed byte-for-byte against source (DIRECTIVE #2). Cross-checked against the design spec's contract; line numbers are **this clone's actual lines** (the spec cites `_termTheme:357`/`_borderColor:2182` from an earlier snapshot — the real lines are **359 / 2206**).

---

## 1 · Executive summary — what the LCARS lane must touch

The term has **no central theme today.** `MaterialApp` uses stock `ThemeData.dark(useMaterial3: true)` (`main.dart:413`) and every colour/glow/font is a **hardcoded const scattered across nine files.** The signature CRT-green look is a small phosphor palette that has been **copy-pasted into six files**:

- `const _bright = Color(0xFF00FF66)` appears in **6 files** — `bus_sidebar.dart:34`, `docking_panel.dart:24`, `help_sheet.dart:17`, `transcript_view.dart:174`, `activity_banner.dart:22`, `fleet_slots_dialog.dart:17`.
- `const _base = Color(0xFF33CC55)` in **5 files** (+ the launch-screen filled-slot dot `main.dart:686`).
- `const _dim = Color(0xFF1E7A38)`, `const _amber = Color(0xFFE5C100)`, `const _bg = Color(0xFF02160A)` each in **4–5 files**.
- The dialog glow `BoxShadow(color: Color(0x6600FF66), blurRadius: 24)` is duplicated in `help_sheet.dart:61` + `fleet_slots_dialog.dart:109`.

**The single highest-value move** is therefore the same one the spec calls for: lift every one of those consts into **one immutable token object** and read it from `Theme.of(context)`. Migrating the code is *mechanical* (each file-local const becomes a token lookup); the CRT look is preserved with **zero visual change** by seeding the `crt` skin with today's exact hexes. LCARS, `dark` and `light` become three more instances of the same contract. The critique confirms this is buildable (`buildable_flutter: true`) and that the CRT swap is achievable (`crt_swap_ok: true`) **provided the token names are frozen first** (see §7).

**Two look-specific branches** must gate off the active skin (not the colours):
1. **CRT decoration** — the scanline/bloom `CustomPainter`s (`_CrtOverlayPainter`, `_WordmarkScanlines`) and the ASCII `+--+` emblem/rule box run **only** in the `crt` skin. LCARS replaces them with drawn elbow frames — which also frees LCARS chrome from the monospace char-width measurement in `mono_font.dart`.
2. **Terminal palette** — the embedded `xterm.dart` terminal **always stays a functional terminal**; only its `TerminalTheme` (`_termTheme`, `main.dart:359`) swaps per skin. Its content (Claude's own ANSI) is never recoloured.

---

## 2 · The token seam (proposed)

Mirrors the web console's `[data-theme]` CSS-var model as a Dart **`ThemeExtension`** — one shared *semantic* contract, four value-maps, presentation extras that read the base colours.

**New file `term/lib/src/ui/theme.dart`:**

```dart
enum NostromoThemeId { crt, lcars, dark, light }   // crt = default (today's look)

@immutable
class NostromoTheme extends ThemeExtension<NostromoTheme> {
  final NostromoThemeId id;
  // semantic colours (filled by every skin — identical NAMES, different values)
  final Color ground, panel, panelAlt, rule, ruleBright, edgeGlow;
  final Color textPrimary, textDim, textFaint;
  final Color accent, ok, active, warn, crit, dark;
  final Color railXo, railCrew;                 // role hue — DISPLAY ONLY (wire frozen)
  Color railColor(Role r) => r == Role.controller ? railXo : railCrew;
  // structure + type
  final double elbowRadius, cornerRadius, pillRadius;
  final String displayFontFamily;               // Antonio in lcars; Menlo/mono in crt
  final TerminalTheme terminalTheme;            // per-skin xterm palette
  // presentation flags (per-skin booleans each surface reads)
  final bool usesScanlines, usesGlow, usesElbows;
  // ... copyWith / lerp (ThemeExtension) ...

  static const NostromoTheme crt   = NostromoTheme(/* today's EXACT hexes → zero visual change */);
  static const NostromoTheme lcars = NostromoTheme(/* warm okudagram palette */);
  static const NostromoTheme dark  = NostromoTheme(/* neutral slate */);
  static const NostromoTheme light = NostromoTheme(/* light fallback */);
}
```

**Wiring (3-layer stack, identical in shape to the web):**
1. **Shared contract (top)** — the frozen semantic *names* live once in `PLANS/nostromo-flag-bridge/design/theme-tokens.{md,json}` (the design lane's single source of truth). The term copies its four value-maps from there. **A divergent token NAME is the one thing that breaks cross-surface parity, so this file lands before any code PR.**
2. **Per-surface binding (middle)** — `theme.dart`'s four `NostromoTheme` consts + a `TerminalTheme` per skin. Selected instance injected at the root: `MaterialApp(theme: ThemeData.dark(useMaterial3: true).copyWith(extensions: [selected]))`. Every widget reads `final t = Theme.of(context).extension<NostromoTheme>()!;`. `TerminalView(theme: t.terminalTheme)`.
3. **Presentation extras (bottom)** — `usesScanlines` / `usesGlow` / `usesElbows` drive the CRT overlay + phosphor `Shadow` + elbow painters. All repeating motion honours `MediaQuery.disableAnimations` and stays **`Timer`-driven, never `AnimationController.repeat()`** (the standing sidebar-leak rule).

**Selection + persistence + hot-swap** — a dependency-free `ValueNotifier<NostromoThemeId>` (`ThemeController`) wrapped in a `ValueListenableBuilder` above `MaterialApp`, exposed via a small `InheritedWidget` (`NostromoThemeScope.of(context)`); a runtime toggle re-themes without relaunch. Persist to `$OBSERVER_TERM_DIR/term-settings.json` (same `File`/`jsonEncode` pattern as `recent_paths.dart`, zero new deps); seed the first-launch default from a new **`OBSERVER_TERM_THEME=crt|lcars|dark|light`** env (added in `term/lib/src/env.dart`), consistent with the other `OBSERVER_TERM_*` levers. Pickers: a help-sheet row + a launch-screen selector + a sidebar-footer control + an optional `⌘Y` / `Ctrl+Shift+Y` cycle shortcut.

---

## 3 · Canonical token contract (CRT ↔ LCARS ↔ web)

The `crt` column is **today's exact code** (verbatim, so migration is zero-visual-change). The `lcars` column is the design spec's proposal. The web column is the matching CSS var so the two renderers share one contract.

| `NostromoTheme` field | CRT value (today — the `crt` skin, verbatim) | LCARS value (design spec) | Web CSS var |
|---|---|---|---|
| `style` | enum tag {crt\|lcars\|dark\|light} | — | `[data-theme]` |
| `ground` | #02160A (green-biased near-black) | #000000 pure black (TNG ground) | `--ground` |
| `panel` | #041F0E (help_sheet _panel) / #0E1613 (transcript _card) | lifted okudagram block | `--surface` |
| `panelAlt` | nested surfaces (per-file) | nested block | `--surface-raised` |
| `rule` | #14361F / dim green hairlines | elbow/rail divider | `--edge / --rule` |
| `ruleBright` | lifted edges | bright endcap | `--edge-bright` |
| `edgeGlow` | #6600FF66 / #1A00FF66 bloom (crt-only) | none (flat LCARS) | `--edge-selected / --glow` |
| `textPrimary` | #00FF66 brightest phosphor (== accent in crt) | #F6E7C8 warm near-white | `--text-primary` |
| `textDim` | #33CC55 mid phosphor / body | tanoi dim | `--text-secondary` |
| `textFaint` | #1E7A38 dim labels | ghost | `--text-tertiary / --text-ghost` |
| `accent` | #00FF66 brand green | #FF9933 tanoi/orange | `--accent` |
| `ok` | #9CFFB8 ack-flash green | LCARS ok hue | `--ok` |
| `active` | filled/active indicator | orange active | `(status)` |
| `warn` | #E5C100 amber | #FFCC66 amber | `--warn` |
| `crit` | #FF5C5C / #FF6B5C red | #FF3355 red-damask | `--crit` |
| `dark` | offline / #5a6b60 | offline grey | `--offline / --dark` |
| `railXo` | #C05E0E controller orange (role, wire-frozen) | amber XO sweep | `(role hue)` |
| `railCrew` | #3A6EA5 worker blue (role, wire-frozen) | blue crew sweep | `(role hue)` |
| `elbowRadius / cornerRadius / pillRadius` | n/a (square CRT: ~3px) | ~28–36px elbow / 999px pill | `--radius-pill / --radius` |
| `displayFontFamily` | Menlo + mono fallback (one face) | Antonio (bundled asset) + Linux-safe fallback | `--font-display / --pixel` |
| `terminalTheme` | _termTheme @ main.dart:359 (VS-Code palette, verbatim) | fg #FFCC99 · bg #000000 · cursor #FF9933 · red #FF3355 · green #99CC99 · yellow #FFCC66 · blue #99CCFF · magenta #CC99CC · cyan #9999CC · white #FFCC99 (bright* lifted ~15%) | `THEMES[id] (xterm)` |
| `usesScanlines / usesGlow / usesElbows (flags)` | scanlines+glow ON, elbows OFF | elbows ON, scanlines+glow OFF | `presentation flags` |

*Open naming item (see §7): three design deliverables currently use three slightly different field vocabularies (`NostromoTokens` vs `NostromoTheme`; `--phos*` vs `--text-*`). The names above follow the term spec (`design[2]`); the **authoritative freeze is the shared `theme-tokens.json` PR**, which must land first. This recon maps code→family; it does not itself freeze the names.*

---

## 4 · Per-surface code map

Every row is a hardcoded theming value confirmed at the cited `file:line`. `→ token` is the `NostromoTheme` field (or presentation flag / `terminalTheme.<slot>`) that replaces it.

### 4.A · NOSTROMO-LINK sidebar + wordmark + CRT overlay  (59 citations)
Files: `term/lib/src/ui/bus_sidebar.dart, term/lib/src/ui/nostromo_art.dart`. The largest and most CRT-heavy surface: the 7 palette consts, per-call phosphor glow (`_style(... glow)` → `Shadow(alpha 0.6, blurRadius)`), the `_CrtOverlayPainter` scanlines + bloom band, the `_WordmarkScanlines` stripe, and the char-measured emblem/rule geometry.

| file:line | element | current CRT value | category | → token |
|---|---|---|---|---|
| `term/lib/src/ui/bus_sidebar.dart:33` | phosphor palette const _bg (window ground / all surface fills) | `Color(0xFF02160A)` | color | `NostromoTheme.ground` |
| `term/lib/src/ui/bus_sidebar.dart:34` | phosphor palette const _bright (primary phosphor / active / newest) | `Color(0xFF00FF66)` | color | `NostromoTheme.textPrimary` |
| `term/lib/src/ui/bus_sidebar.dart:35` | phosphor palette const _base (normal body phosphor) | `Color(0xFF33CC55)` | color | `NostromoTheme.textDim` |
| `term/lib/src/ui/bus_sidebar.dart:36` | phosphor palette const _dim (rules, captions, idle, secondary) | `Color(0xFF1E7A38)` | color | `NostromoTheme.textFaint` |
| `term/lib/src/ui/bus_sidebar.dart:37` | palette const _amber (QUEUED / warn / AUTO / userActive / 70%+ usage) | `Color(0xFFE5C100)` | semantic-status | `NostromoTheme.warn` |
| `term/lib/src/ui/bus_sidebar.dart:38` | palette const _ackFlash (ACK flash tag color) | `Color(0xFF9CFFB8)` | semantic-status | `NostromoTheme.ok` |
| `term/lib/src/ui/bus_sidebar.dart:39` | palette const _red (OFFLINE / err / LOGIN? / 90%+ usage / disconnected LED) | `Color(0xFFFF5C5C)` | semantic-status | `NostromoTheme.crit` |
| `term/lib/src/ui/bus_sidebar.dart:225` | ACK-flash hold duration Timer | `Duration(milliseconds: 700)` | motion | `motion timing (per-skin presentation)` |
| `term/lib/src/ui/bus_sidebar.dart:339` | typewriter reveal AnimationController duration | `Duration(milliseconds: 600)` | motion | `motion timing (per-skin presentation)` |
| `term/lib/src/ui/bus_sidebar.dart:341` | boot sequence AnimationController duration | `Duration(milliseconds: 2600)` | motion | `motion timing (per-skin presentation)` |
| `term/lib/src/ui/bus_sidebar.dart:347` | cursor-blink Timer.periodic period | `Duration(milliseconds: 600)` | motion | `motion timing (per-skin presentation)` |
| `term/lib/src/ui/bus_sidebar.dart:350` | clock/countdown tick Timer.periodic period | `Duration(seconds: 1)` | motion | `motion timing (per-skin presentation)` |
| `term/lib/src/ui/bus_sidebar.dart:406` | sidebar root surface fill | `Container(color: _bg)` | material-theme | `MaterialApp.theme.extensions[NostromoTheme]` |
| `term/lib/src/ui/bus_sidebar.dart:444` | boot-crawl ship ASCII glow | `glow: 8` | glow-shadow | `NostromoTheme.edgeGlow + usesGlow` |
| `term/lib/src/ui/bus_sidebar.dart:473` | section-header font size (TRAFFIC LOG / ROSTER / ACCOUNTS) | `size: 10` | font | `displayFontFamily / type-scale` |
| `term/lib/src/ui/bus_sidebar.dart:482` | footer Weyland-Yutani tag font size | `size: 8` | font | `displayFontFamily / type-scale` |
| `term/lib/src/ui/bus_sidebar.dart:485` | LINK online/offline color + glyph | `connected ? 'LINK ● ONLINE'/_bright : 'LINK ○ OFFLINE'/_red` | semantic-status | `linkStatus` |
| `term/lib/src/ui/bus_sidebar.dart:502` | BUS/usage meter fill glyphs | `'█' * on + '░' * (cells - on)` | other | `meterGlyphs` |
| `term/lib/src/ui/bus_sidebar.dart:535` | failover AUTO/MANUAL toggle color | `m.autoswap ? _amber : _base` | semantic-status | `failoverModeColor` |
| `term/lib/src/ui/bus_sidebar.dart:578` | active-account marker color | `a.isActive ? _bright : _dim` | semantic-status | `accountActive` |
| `term/lib/src/ui/bus_sidebar.dart:655` | pill-button border width | `Border.all(color: color, width: 1)` | border | `NostromoTheme.rule` |
| `term/lib/src/ui/bus_sidebar.dart:656` | pill-button label glow | `glow: 4` | glow-shadow | `NostromoTheme.edgeGlow + usesGlow` |
| `term/lib/src/ui/bus_sidebar.dart:656` | pill-button label font size | `size: 9` | font | `displayFontFamily / type-scale` |
| `term/lib/src/ui/bus_sidebar.dart:679` | ACCOUNTS usage-bar threshold->color (90/70) | `util>=90 ? _red : (util>=70 ? _amber : _base)` | semantic-status | `usageBarStatus` |
| `term/lib/src/ui/bus_sidebar.dart:722` | TRAFFIC LOG tag->color mapping (QUEUED/ACK/OK) | `'QUEUED' => _amber, 'ACK' => _ackFlash, _ => _base` | semantic-status | `statusTagColor` |
| `term/lib/src/ui/bus_sidebar.dart:759` | TRAFFIC LOG [tag] flash glow (flash vs steady) | `glow: r.flash ? 10 : 4` | glow-shadow | `NostromoTheme.edgeGlow + usesGlow` |
| `term/lib/src/ui/bus_sidebar.dart:862` | ROSTER LED glyph glow | `glow: 6` | glow-shadow | `NostromoTheme.edgeGlow + usesGlow` |
| `term/lib/src/ui/bus_sidebar.dart:948` | spawn-confirm dialog background | `backgroundColor: _bg` | material-theme | `MaterialApp.theme.extensions[NostromoTheme]` |
| `term/lib/src/ui/bus_sidebar.dart:950` | spawn-confirm dialog border side color | `BorderSide(color: _base)` | border | `NostromoTheme.rule` |
| `term/lib/src/ui/bus_sidebar.dart:951` | spawn-confirm dialog corner radius | `BorderRadius.circular(4)` | border | `NostromoTheme.rule` |
| `term/lib/src/ui/bus_sidebar.dart:953` | spawn-confirm dialog title font size | `size: 14` | font | `displayFontFamily / type-scale` |
| `term/lib/src/ui/bus_sidebar.dart:958` | spawn-confirm dialog body/action font size | `size: 12` | font | `displayFontFamily / type-scale` |
| `term/lib/src/ui/bus_sidebar.dart:974` | ROSTER LED glyph+color mapping (_ledFor) | `○=_red, ◍=_dim, ◉=_bright, ◐=_amber, ●=_bright, ·=_dim` | semantic-status | `rosterLed` |
| `term/lib/src/ui/bus_sidebar.dart:998` | _style default glow radius | `double glow = 4` | glow-shadow | `NostromoTheme.edgeGlow + usesGlow` |
| `term/lib/src/ui/bus_sidebar.dart:998` | _style default body font size | `double size = 11` | font | `displayFontFamily / type-scale` |
| `term/lib/src/ui/bus_sidebar.dart:1000` | mono font family + fallback stack (all body text) | `fontFamily: kMonoFontFamily, fontFamilyFallback: kMonoFontFallback` | font | `displayFontFamily / type-scale` |
| `term/lib/src/ui/bus_sidebar.dart:1004` | _style line height | `height: 1.25` | font | `displayFontFamily / type-scale` |
| `term/lib/src/ui/bus_sidebar.dart:1006` | _style core phosphor glow Shadow (every glowing glyph) | `Shadow(color: color.withValues(alpha: 0.6), blurRadius: glow)` | glow-shadow | `NostromoTheme.edgeGlow + usesGlow` |
| `term/lib/src/ui/bus_sidebar.dart:1012` | _line default glow radius | `double glow = 4` | glow-shadow | `NostromoTheme.edgeGlow + usesGlow` |
| `term/lib/src/ui/bus_sidebar.dart:1035` | glyph-width measurement font size (mono coupling) | `fontSize: 11` | font | `displayFontFamily / type-scale` |
| `term/lib/src/ui/bus_sidebar.dart:1056` | +--+ horizontal rule (flat, no bloom) | `glow: 0` | glow-shadow | `NostromoTheme.edgeGlow + usesGlow` |
| `term/lib/src/ui/bus_sidebar.dart:1078` | NOSTROMO wordmark font size | `fontSize: 46` | font | `displayFontFamily / type-scale` |
| `term/lib/src/ui/bus_sidebar.dart:1079` | NOSTROMO wordmark weight | `fontWeight: FontWeight.w800` | font | `displayFontFamily / type-scale` |
| `term/lib/src/ui/bus_sidebar.dart:1080` | NOSTROMO wordmark letter spacing | `letterSpacing: 7` | font | `displayFontFamily / type-scale` |
| `term/lib/src/ui/bus_sidebar.dart:1081` | NOSTROMO wordmark line height (MISSED by survey) | `height: 1.0` | font | `displayFontFamily / type-scale` |
| `term/lib/src/ui/bus_sidebar.dart:1084` | NOSTROMO wordmark inner glow Shadow | `Shadow(color: Color(0xE600FF66), blurRadius: 14)` | glow-shadow | `NostromoTheme.edgeGlow` |
| `term/lib/src/ui/bus_sidebar.dart:1085` | NOSTROMO wordmark outer glow Shadow | `Shadow(color: Color(0x8000FF66), blurRadius: 30)` | glow-shadow | `NostromoTheme.edgeGlow` |
| `term/lib/src/ui/bus_sidebar.dart:1089` | wordmark text content | `'NOSTROMO'` | other | `wordmarkText` |
| `term/lib/src/ui/bus_sidebar.dart:1098` | wordmark CRT scanline stripe painter params | `_WordmarkScanlines(gap: 7, thickness: 2, color: _bg)` | scanline-overlay | `usesScanlines (crt-only)` |
| `term/lib/src/ui/bus_sidebar.dart:1140` | CRT overlay scanline stripe color/opacity | `Colors.black.withValues(alpha: 0.10)` | scanline-overlay | `usesScanlines (crt-only)` |
| `term/lib/src/ui/bus_sidebar.dart:1141` | CRT overlay scanline vertical spacing | `y += 3` | scanline-overlay | `usesScanlines (crt-only)` |
| `term/lib/src/ui/bus_sidebar.dart:1142` | CRT overlay scanline thickness | `Rect.fromLTWH(0, y, s.width, 1)` | scanline-overlay | `usesScanlines (crt-only)` |
| `term/lib/src/ui/bus_sidebar.dart:1149` | static CRT top bloom band gradient colors | `colors: [Color(0x1A00FF66), Color(0x0000FF66)]` | scanline-overlay | `NostromoTheme.edgeGlow` |
| `term/lib/src/ui/bus_sidebar.dart:1150` | static CRT bloom band height | `Rect.fromLTWH(0, 0, s.width, 40)` | scanline-overlay | `NostromoTheme.edgeGlow + usesGlow` |
| `term/lib/src/ui/nostromo_art.dart:11` | kNostromoShip boot-crawl ASCII art | `const List<String> kNostromoShip = [ ... ] (8 rows, r'<____   18092460` | other | `motion timing (per-skin presentation)` |
| `term/lib/src/ui/nostromo_art.dart:23` | kNostromoEmblem compact 3-line mark | `const List<String> kNostromoEmblem = [ r'  __/ NOSTROMO \__', ... ]` | other | `asciiEmblem` |
| `term/lib/src/ui/nostromo_art.dart:39` | kEmblemRows winged-pillar interior rows | `const List<String> kEmblemRows = [ r'\\\\  \|\|  ////', r'\\\\\|\|////` | other | `asciiEmblemRows` |
| `term/lib/src/ui/nostromo_art.dart:46` | Weyland-Yutani corporate footer wordmark text | `const String kWeylandYutani = 'WEYLAND-YUTANI · BUILDING BETTER WORLDS` | other | `footerWordmark` |
| `term/lib/src/ui/nostromo_art.dart:49` | kBootCrawl power-on banner lines | `['MU/TH/UR 6000', 'WEYLAND-YUTANI CORP.', '> ESTABLISHING BUS LINK ...` | other | `motion timing (per-skin presentation)` |

### 4.B · App shell, role border, launch screen, bottom PICK/shortcut dock, embedded xterm TerminalTheme  (58 citations)
Files: `term/lib/main.dart`. `ThemeData.dark` (the seam root), the full **`_termTheme` `TerminalTheme` (all 23 slots → `terminalTheme.*`)**, `_borderColor()` role hues (→ `railXo`/`railCrew`, **wire-frozen — display only**), dock icons, launch-screen decorations, the filled-slot dot, and the `_ShortcutBar` bottom PICK/hint dock.

| file:line | element | current CRT value | category | → token |
|---|---|---|---|---|
| `term/lib/main.dart:360` | _termTheme slot: cursor | `Color(0xAAAEAFAD)` | color | `terminalTheme.cursor` |
| `term/lib/main.dart:361` | _termTheme slot: selection | `Color(0xAAAEAFAD)` | color | `terminalTheme.selection` |
| `term/lib/main.dart:362` | _termTheme slot: foreground | `Color(0xFFFFFFFF)` | color | `terminalTheme.foreground` |
| `term/lib/main.dart:363` | _termTheme slot: background | `Color(0xFF000000)` | color | `terminalTheme.background` |
| `term/lib/main.dart:364` | _termTheme ANSI 0: black | `Color(0xFF000000)` | color | `terminalTheme.black` |
| `term/lib/main.dart:365` | _termTheme ANSI 1: red | `Color(0xFFCD3131)` | color | `terminalTheme.red` |
| `term/lib/main.dart:366` | _termTheme ANSI 2: green | `Color(0xFF0DBC79)` | color | `terminalTheme.green` |
| `term/lib/main.dart:367` | _termTheme ANSI 3: yellow | `Color(0xFFE5E510)` | color | `terminalTheme.yellow` |
| `term/lib/main.dart:368` | _termTheme ANSI 4: blue | `Color(0xFF2472C8)` | color | `terminalTheme.blue` |
| `term/lib/main.dart:369` | _termTheme ANSI 5: magenta | `Color(0xFFBC3FBC)` | color | `terminalTheme.magenta` |
| `term/lib/main.dart:370` | _termTheme ANSI 6: cyan | `Color(0xFF11A8CD)` | color | `terminalTheme.cyan` |
| `term/lib/main.dart:371` | _termTheme ANSI 7: white(37) | `Color(0xFFFFFFFF)` | color | `terminalTheme.white` |
| `term/lib/main.dart:372` | _termTheme bright 8: brightBlack | `Color(0xFF999999)` | color | `terminalTheme.brightBlack` |
| `term/lib/main.dart:373` | _termTheme bright 9: brightRed | `Color(0xFFF14C4C)` | color | `terminalTheme.brightRed` |
| `term/lib/main.dart:374` | _termTheme bright 10: brightGreen | `Color(0xFF23D18B)` | color | `terminalTheme.brightGreen` |
| `term/lib/main.dart:375` | _termTheme bright 11: brightYellow | `Color(0xFFF5F543)` | color | `terminalTheme.brightYellow` |
| `term/lib/main.dart:376` | _termTheme bright 12: brightBlue | `Color(0xFF3B8EEA)` | color | `terminalTheme.brightBlue` |
| `term/lib/main.dart:377` | _termTheme bright 13: brightMagenta | `Color(0xFFD670D6)` | color | `terminalTheme.brightMagenta` |
| `term/lib/main.dart:378` | _termTheme bright 14: brightCyan | `Color(0xFF29B8DB)` | color | `terminalTheme.brightCyan` |
| `term/lib/main.dart:379` | _termTheme bright 15: brightWhite | `Color(0xFFFFFFFF)` | color | `terminalTheme.brightWhite` |
| `term/lib/main.dart:380` | _termTheme slot: searchHitBackground | `Color(0xFFFFFF2B)` | color | `terminalTheme.searchHitBackground` |
| `term/lib/main.dart:381` | _termTheme slot: searchHitBackgroundCurrent | `Color(0xFF31FF26)` | color | `terminalTheme.searchHitBackgroundCurrent` |
| `term/lib/main.dart:382` | _termTheme slot: searchHitForeground | `Color(0xFF000000)` | color | `terminalTheme.searchHitForeground` |
| `term/lib/main.dart:413` | MaterialApp.theme — global app ThemeData (STOCK Material, no NOSTROMO theme yet) | `ThemeData.dark(useMaterial3: true)` | material-theme | `MaterialApp.theme.extensions[NostromoTheme]` |
| `term/lib/main.dart:604` | CREW SLOTS panel fill (BoxDecoration.color) | `Colors.white.withValues(alpha: 0.04)` | color | `terminalTheme.*` |
| `term/lib/main.dart:606` | CREW SLOTS panel border (Border.all) | `Colors.white12` | border | `terminalTheme.*` |
| `term/lib/main.dart:615` | MISSED: CREW SLOTS heading letterSpacing | `letterSpacing: 2` | typography | `terminalTheme.*` |
| `term/lib/main.dart:616` | MISSED: CREW SLOTS heading fontSize | `fontSize: 12` | typography | `terminalTheme.*` |
| `term/lib/main.dart:617` | MISSED: CREW SLOTS heading fontWeight | `fontWeight: FontWeight.w700` | typography | `terminalTheme.*` |
| `term/lib/main.dart:618` | 'CREW SLOTS' heading text color | `Colors.white70` | color | `terminalTheme.*` |
| `term/lib/main.dart:621` | slots count subtext color | `Colors.white38` | color | `terminalTheme.*` |
| `term/lib/main.dart:621` | MISSED: slots count subtext fontSize | `fontSize: 11` | typography | `terminalTheme.*` |
| `term/lib/main.dart:634` | CREW SLOTS body text color | `Colors.white38` | color | `terminalTheme.*` |
| `term/lib/main.dart:634` | MISSED: CREW SLOTS body fontSize + line height | `fontSize: 11, height: 1.4` | typography | `terminalTheme.*` |
| `term/lib/main.dart:642` | empty-slots italic hint text color | `Colors.white54` | color | `terminalTheme.*` |
| `term/lib/main.dart:686` | fleet slot status dot — FILLED/running | `const Color(0xFF33CC55) (filled branch)` | semantic-status | `terminalTheme.*` |
| `term/lib/main.dart:686` | fleet slot status dot — EMPTY/allocated | `Colors.white24 (else branch)` | semantic-status | `terminalTheme.*` |
| `term/lib/main.dart:695` | MISSED: slot-tile mono label fontSize | `fontSize: 12` | typography | `terminalTheme.*` |
| `term/lib/main.dart:702` | slot tile role-label text color | `Colors.white38` | color | `terminalTheme.*` |
| `term/lib/main.dart:731` | MISSED: NOSTROMO title fontSize | `fontSize: 28` | typography | `displayFontFamily / type-scale` |
| `term/lib/main.dart:732` | MISSED: NOSTROMO title fontWeight | `fontWeight: FontWeight.w600` | typography | `displayFontFamily / type-scale` |
| `term/lib/main.dart:733` | MISSED: NOSTROMO title letterSpacing | `letterSpacing: 3` | typography | `displayFontFamily / type-scale` |
| `term/lib/main.dart:737` | 'fleet console' subtitle text color | `Colors.white70` | color | `NostromoTheme.rule / panelAlt (neutral)` |
| `term/lib/main.dart:737` | MISSED: fleet console subtitle letterSpacing | `letterSpacing: 1` | typography | `displayFontFamily / type-scale` |
| `term/lib/main.dart:744` | broker-warning banner bg (BoxDecoration.color) | `Colors.amber.shade900.withValues(alpha: 0.35)` | semantic-status | `statusWarnBg` |
| `term/lib/main.dart:898` | dock icon — CONTROLLER variant selector | `setDockIcon('controller')` | dock-icon | `dockIconController` |
| `term/lib/main.dart:900` | dock icon — WORKER variant selector | `setDockIcon('worker')` | dock-icon | `dockIconWorker` |
| `term/lib/main.dart:2208` | _borderColor() WORKER pane frame border | `const Color(0xFF3a6ea5)` | border | `NostromoTheme.railCrew` |
| `term/lib/main.dart:2209` | _borderColor() CONTROLLER pane frame border | `const Color(0xFFc05e0e)` | border | `NostromoTheme.railXo` |
| `term/lib/main.dart:2226` | MISSED: _measureTermCell() inline font (fontFamily+fontSize+height) | `TextStyle(fontFamily: 'monospace', fontSize: 13.0, height: 1.2)` | typography-coupling | `displayFontFamily / type-scale` |
| `term/lib/main.dart:2517` | _Statusbar bg when PAUSED | `Colors.amber.shade900.withValues(alpha: 0.45)` | semantic-status | `statusPausedBg` |
| `term/lib/main.dart:2518` | _Statusbar bg normal (non-paused) | `Colors.black.withValues(alpha: 0.3)` | color | `NostromoTheme.rule / panelAlt (neutral)` |
| `term/lib/main.dart:2524` | MISSED: _Statusbar text fontSize | `fontSize: 12` | typography | `displayFontFamily / type-scale` |
| `term/lib/main.dart:2525` | _Statusbar text color | `Colors.white` | color | `NostromoTheme.rule / panelAlt (neutral)` |
| `term/lib/main.dart:2542` | _ShortcutBar (bottom dock) bg | `Colors.black.withValues(alpha: 0.35)` | color | `NostromoTheme.rule / panelAlt (neutral)` |
| `term/lib/main.dart:2553` | MISSED: _ShortcutBar text fontSize | `fontSize: 11` | typography | `displayFontFamily / type-scale` |
| `term/lib/main.dart:2554` | _ShortcutBar label text color | `Colors.white60` | color | `NostromoTheme.rule / panelAlt (neutral)` |
| `term/lib/main.dart:2558` | _ShortcutBar KEY text color | `Colors.white` | color | `NostromoTheme.rule / panelAlt (neutral)` |

### 4.C · CURRENT DIRECTIVE activity banner + help sheet  (35 citations)
Files: `term/lib/src/ui/activity_banner.dart, term/lib/src/ui/help_sheet.dart`. Both re-derive the phosphor palette; `activity_banner.dart:217` uses a *different* glow alpha (0.55 vs the sidebar's 0.6) — a token unifies them. `help_sheet.dart:15-20` is a verbatim palette copy (prime consolidation target).

| file:line | element | current CRT value | category | → token |
|---|---|---|---|---|
| `term/lib/src/ui/activity_banner.dart:21` | banner background const _bg (CRT-phosphor strip fill) | `Color(0xFF02160A)` | color | `NostromoTheme.ground` |
| `term/lib/src/ui/activity_banner.dart:22` | primary phosphor green const _bright (directive value text) | `Color(0xFF00FF66)` | color | `NostromoTheme.textPrimary` |
| `term/lib/src/ui/activity_banner.dart:23` | dim green const _dim (MU/TH/UR label prefix) | `Color(0xFF1E7A38)` | color | `NostromoTheme.textFaint` |
| `term/lib/src/ui/activity_banner.dart:174` | strip inner padding | `EdgeInsets.symmetric(horizontal: 10, vertical: 4)` | other | `bannerPadding` |
| `term/lib/src/ui/activity_banner.dart:220` | banner text fontSize in _style() | `fontSize: 12` | font | `displayFontFamily / type-scale` |
| `term/lib/src/ui/activity_banner.dart:222` | per-glyph phosphor glow in _style() | `Shadow(color: c.withValues(alpha: 0.55), blurRadius: 4)` | glow-shadow | `NostromoTheme.edgeGlow + usesGlow` |
| `term/lib/src/ui/help_sheet.dart:15` | dialog background const _bg | `Color(0xFF02160A)` | color | `NostromoTheme.ground` |
| `term/lib/src/ui/help_sheet.dart:16` | panel/header-footer fill const _panel | `Color(0xFF041F0E)` | color | `NostromoTheme.panel` |
| `term/lib/src/ui/help_sheet.dart:17` | bright phosphor const _bright | `Color(0xFF00FF66)` | color | `NostromoTheme.textPrimary` |
| `term/lib/src/ui/help_sheet.dart:18` | body text green const _base | `Color(0xFF33CC55)` | color | `NostromoTheme.textDim` |
| `term/lib/src/ui/help_sheet.dart:19` | dim green const _dim | `Color(0xFF1E7A38)` | color | `NostromoTheme.textFaint` |
| `term/lib/src/ui/help_sheet.dart:20` | amber accent const _amber (XO/section headings) | `Color(0xFFE5C100)` | semantic-status | `NostromoTheme.warn` |
| `term/lib/src/ui/help_sheet.dart:27` | modal barrier/scrim color | `Colors.black.withValues(alpha: 0.72)` | material-theme | `NostromoTheme.rule / panelAlt (neutral)` |
| `term/lib/src/ui/help_sheet.dart:58` | dialog outer border | `Border.all(color: _base, width: 1)` | border | `NostromoTheme.rule` |
| `term/lib/src/ui/help_sheet.dart:59` | dialog corner radius | `BorderRadius.circular(4)` | border | `NostromoTheme.rule` |
| `term/lib/src/ui/help_sheet.dart:61` | dialog outer phosphor glow (edge bloom) | `BoxShadow(color: Color(0x6600FF66), blurRadius: 24)` | glow-shadow | `NostromoTheme.edgeGlow` |
| `term/lib/src/ui/help_sheet.dart:69` | default body fontSize | `fontSize: 13` | font | `displayFontFamily / type-scale` |
| `term/lib/src/ui/help_sheet.dart:70` | default body line height | `height: 1.5` | font | `displayFontFamily / type-scale` |
| `term/lib/src/ui/help_sheet.dart:119` | header bottom divider border | `Border(bottom: BorderSide(color: _dim))` | border | `NostromoTheme.rule` |
| `term/lib/src/ui/help_sheet.dart:128` | header title font weight (MISSED by survey) | `FontWeight.w700` | font | `displayFontFamily / type-scale` |
| `term/lib/src/ui/help_sheet.dart:129` | header title letter spacing | `letterSpacing: 2.5` | font | `displayFontFamily / type-scale` |
| `term/lib/src/ui/help_sheet.dart:130` | header title fontSize | `fontSize: 14` | font | `displayFontFamily / type-scale` |
| `term/lib/src/ui/help_sheet.dart:136` | close IconButton icon | `Icon(Icons.close, size: 18, color: _dim)` | dock-icon | `chromeIcon` |
| `term/lib/src/ui/help_sheet.dart:146` | prose paragraph line height | `height: 1.55` | font | `displayFontFamily / type-scale` |
| `term/lib/src/ui/help_sheet.dart:158` | section heading font weight (MISSED by survey) | `FontWeight.w700` | font | `displayFontFamily / type-scale` |
| `term/lib/src/ui/help_sheet.dart:159` | section heading letter spacing | `letterSpacing: 2` | font | `displayFontFamily / type-scale` |
| `term/lib/src/ui/help_sheet.dart:160` | section heading fontSize | `fontSize: 11` | font | `displayFontFamily / type-scale` |
| `term/lib/src/ui/help_sheet.dart:164` | section trailing divider | `Divider(color: _dim, height: 1)` | border | `NostromoTheme.rule` |
| `term/lib/src/ui/help_sheet.dart:178` | command-name font weight (MISSED by survey) | `FontWeight.w600` | font | `displayFontFamily / type-scale` |
| `term/lib/src/ui/help_sheet.dart:206` | keycap border | `Border.all(color: _dim)` | border | `NostromoTheme.rule` |
| `term/lib/src/ui/help_sheet.dart:207` | keycap corner radius | `BorderRadius.circular(3)` | border | `NostromoTheme.rule` |
| `term/lib/src/ui/help_sheet.dart:211` | keycap label fontSize | `fontSize: 12` | font | `displayFontFamily / type-scale` |
| `term/lib/src/ui/help_sheet.dart:211` | keycap label font weight (MISSED by survey) | `FontWeight.w600` | font | `displayFontFamily / type-scale` |
| `term/lib/src/ui/help_sheet.dart:228` | legend name font weight (MISSED by survey) | `FontWeight.w600` | font | `displayFontFamily / type-scale` |
| `term/lib/src/ui/help_sheet.dart:244` | footer hint fontSize | `fontSize: 11` | font | `displayFontFamily / type-scale` |

### 4.D · Docking panel, crew-slots dialog, layout picker (input/PICK-row TextField), transcript view  (32 citations)
Files: `term/lib/src/ui/docking_panel.dart, fleet_slots_dialog.dart, layout_picker.dart, transcript_view.dart`. `docking_panel` / `fleet_slots_dialog` re-derive the phosphor palette; `layout_picker.dart:164` is the closest thing to a **PICK-row / input dock** (`TextField` — currently *default* Material decoration, a styling gap to fill from tokens); `transcript_view.dart:168-176` is the deliberately **readable** (non-phosphor) palette — the token contract must give the `crt` skin readable values here distinct from phosphor, and `lcars`/`dark`/`light` supply their own.

| file:line | element | current CRT value | category | → token |
|---|---|---|---|---|
| `term/lib/src/ui/docking_panel.dart:24` | DOCKING panel primary phosphor const _bright | `Color(0xFF00FF66)` | color | `NostromoTheme.textPrimary` |
| `term/lib/src/ui/docking_panel.dart:25` | phosphor base const _base | `Color(0xFF33CC55)` | color | `NostromoTheme.textDim` |
| `term/lib/src/ui/docking_panel.dart:26` | phosphor dim const _dim | `Color(0xFF1E7A38)` | color | `NostromoTheme.textFaint` |
| `term/lib/src/ui/docking_panel.dart:27` | amber const _amber | `Color(0xFFE5C100)` | semantic-status | `NostromoTheme.warn` |
| `term/lib/src/ui/docking_panel.dart:28` | red const _red | `Color(0xFFFF5C5C)` | semantic-status | `NostromoTheme.crit` |
| `term/lib/src/ui/docking_panel.dart:306` | QR code container background (Container color) | `Colors.white` | other | `NostromoTheme.rule / panelAlt (neutral)` |
| `term/lib/src/ui/docking_panel.dart:313` | QrImageView backgroundColor | `Colors.white` | other | `NostromoTheme.rule / panelAlt (neutral)` |
| `term/lib/src/ui/fleet_slots_dialog.dart:15` | dialog body background const _bg | `Color(0xFF02160A)` | color | `NostromoTheme.ground` |
| `term/lib/src/ui/fleet_slots_dialog.dart:16` | dialog header-strip background const _panel | `Color(0xFF041F0E)` | color | `NostromoTheme.panel` |
| `term/lib/src/ui/fleet_slots_dialog.dart:17` | phosphor bright const _bright | `Color(0xFF00FF66)` | color | `NostromoTheme.textPrimary` |
| `term/lib/src/ui/fleet_slots_dialog.dart:18` | phosphor base const _base | `Color(0xFF33CC55)` | color | `NostromoTheme.textDim` |
| `term/lib/src/ui/fleet_slots_dialog.dart:19` | phosphor dim const _dim | `Color(0xFF1E7A38)` | color | `NostromoTheme.textFaint` |
| `term/lib/src/ui/fleet_slots_dialog.dart:25` | showDialog barrierColor (modal scrim) | `Colors.black.withValues(alpha: 0.72)` | material-theme | `NostromoTheme.rule / panelAlt (neutral)` |
| `term/lib/src/ui/fleet_slots_dialog.dart:109` | dialog outer BoxShadow — phosphor edge bloom | `BoxShadow(color: Color(0x6600FF66), blurRadius: 24)` | glow-shadow | `NostromoTheme.edgeGlow` |
| `term/lib/src/ui/fleet_slots_dialog.dart:117` | dialog DefaultTextStyle body fontSize (missed) | `fontSize: 13` | typography | `displayFontFamily / type-scale` |
| `term/lib/src/ui/fleet_slots_dialog.dart:187` | CREW SLOTS header letterSpacing (missed by survey findings) | `letterSpacing: 2.5` | typography | `displayFontFamily / type-scale` |
| `term/lib/src/ui/fleet_slots_dialog.dart:188` | CREW SLOTS header fontSize (missed) | `fontSize: 14` | typography | `displayFontFamily / type-scale` |
| `term/lib/src/ui/layout_picker.dart:167` | PICK-row/input-dock TextField InputDecoration (labelText/hintText, isDense) | `default InputDecoration — NO hintStyle / fillColor / focusedBorder (in` | material-theme | `NostromoTheme.rule` |
| `term/lib/src/ui/layout_picker.dart:191` | empty-state 'No saved layouts yet' text color | `TextStyle(color: Colors.white70)` | material-theme | `NostromoTheme.rule / panelAlt (neutral)` |
| `term/lib/src/ui/layout_picker.dart:243` | status-line text color (Saved/Applied/failed messages) | `TextStyle(color: Colors.white70, fontSize: 12)` | material-theme | `displayFontFamily / type-scale` |
| `term/lib/src/ui/transcript_view.dart:168` | readable transcript background const _bg | `Color(0xFF0A0E0C)` | color | `NostromoTheme.ground` |
| `term/lib/src/ui/transcript_view.dart:169` | turn/tool card background const _card | `Color(0xFF0E1613)` | color | `NostromoTheme.panel` |
| `term/lib/src/ui/transcript_view.dart:170` | card border / header divider / tool-panel separators const _line | `Color(0xFF14361F)` | border | `NostromoTheme.rule` |
| `term/lib/src/ui/transcript_view.dart:171` | primary readable body ink const _ink | `Color(0xFFDCEBE0)` | color | `NostromoTheme.textPrimary` |
| `term/lib/src/ui/transcript_view.dart:172` | secondary ink const _ink2 | `Color(0xFFA9C4B2)` | color | `NostromoTheme.textDim` |
| `term/lib/src/ui/transcript_view.dart:173` | dim readable ink const _dim | `Color(0xFF6F9E7E)` | color | `NostromoTheme.textFaint` |
| `term/lib/src/ui/transcript_view.dart:174` | phosphor accent const _bright | `Color(0xFF00FF66)` | color | `NostromoTheme.textPrimary` |
| `term/lib/src/ui/transcript_view.dart:175` | amber const _amber | `Color(0xFFE5C100)` | semantic-status | `NostromoTheme.warn` |
| `term/lib/src/ui/transcript_view.dart:176` | red const _red | `Color(0xFFFF6B5C)` | semantic-status | `NostromoTheme.crit` |
| `term/lib/src/ui/transcript_view.dart:276` | header background (inline literal, not a named const) | `Color(0xFF041F0E)` | color | `NostromoTheme.panel` |
| `term/lib/src/ui/transcript_view.dart:418` | tool full-input panel background (inline literal) | `Color(0xFF0B120E)` | color | `readableToolInputBg` |
| `term/lib/src/ui/transcript_view.dart:431` | tool verbatim-output panel background (inline literal) | `Color(0xFF080D0A)` | color | `readableToolOutputBg` |

### 4.E · Cross-cutting: palette duplication, glow scale, scanlines, fonts, motion, existing plumbing  (33 citations)
Scope: `term/lib/**`. Architecture-level facts that shape the contract.

| file:line | element | current CRT value | category | → token |
|---|---|---|---|---|
| `term/lib/main.dart:194` | setDockIcon(variant) — native dock-icon role switch | `Future<void> setDockIcon(String variant) async { ... _windowChannel.in` | dock-icon | `dockIconController / dockIconWorker` |
| `term/lib/main.dart:359` | _termTheme — xterm ANSI palette (16 colors + cursor/selection) _(value at :366)_ | `const _termTheme = TerminalTheme(green: 0xFF0DBC79, brightGreen: 0xFF2` | color | `terminalTheme.cursor` |
| `term/lib/main.dart:413` | root MaterialApp theme (only theme plumbing that exists) | `theme: ThemeData.dark(useMaterial3: true)` | material-theme | `MaterialApp.theme.extensions[NostromoTheme]` |
| `term/lib/main.dart:686` | inline slot-filled dot color (leaked literal, not a const) | `s.filled ? const Color(0xFF33CC55) : Colors.white24` | color | `terminalTheme.*` |
| `term/lib/main.dart:2208` | per-role window border tint (worker) | `widget.role == Role.worker ? const Color(0xFF3a6ea5) : const Color(0xF` | color | `NostromoTheme.railCrew` |
| `term/lib/src/ui/bus_sidebar.dart:33` | phosphor ground const _bg (canonical copy) | `const _bg = Color(0xFF02160A)` | color | `NostromoTheme.ground` |
| `term/lib/src/ui/bus_sidebar.dart:34` | primary phosphor const _bright | `const _bright = Color(0xFF00FF66)` | color | `NostromoTheme.textPrimary` |
| `term/lib/src/ui/bus_sidebar.dart:35` | body phosphor const _base | `const _base = Color(0xFF33CC55)` | color | `NostromoTheme.textDim` |
| `term/lib/src/ui/bus_sidebar.dart:36` | secondary/label phosphor const _dim | `const _dim = Color(0xFF1E7A38)` | color | `NostromoTheme.textFaint` |
| `term/lib/src/ui/bus_sidebar.dart:37` | warn/AUTO-armed status const _amber | `const _amber = Color(0xFFE5C100)` | semantic-status | `NostromoTheme.warn` |
| `term/lib/src/ui/bus_sidebar.dart:38` | ACK-flash highlight const _ackFlash | `const _ackFlash = Color(0xFF9CFFB8)` | color | `NostromoTheme.ok` |
| `term/lib/src/ui/bus_sidebar.dart:39` | critical/error status const _red | `const _red = Color(0xFFFF5C5C)` | semantic-status | `NostromoTheme.crit` |
| `term/lib/src/ui/bus_sidebar.dart:347` | cursor blink via Timer.periodic (the 'Timer not repeat()' rule) | `_cursorTimer = Timer.periodic(const Duration(milliseconds: 600), ...) ` | motion | `motion timing (per-skin presentation)` |
| `term/lib/src/ui/bus_sidebar.dart:380` | reduced-motion guard (boot animation skip) | `final reduceMotion = MediaQuery.maybeOf(context)?.disableAnimations ??` | motion | `motion timing (per-skin presentation)` |
| `term/lib/src/ui/bus_sidebar.dart:1006` | default text phosphor-bloom Shadow (glow default 4) | `[Shadow(color: color.withValues(alpha: 0.6), blurRadius: glow)] (glow>` | glow-shadow | `NostromoTheme.edgeGlow + usesGlow` |
| `term/lib/src/ui/bus_sidebar.dart:1084` | NOSTROMO wordmark inner bloom Shadow | `Shadow(color: Color(0xE600FF66), blurRadius: 14)` | glow-shadow | `NostromoTheme.edgeGlow` |
| `term/lib/src/ui/bus_sidebar.dart:1085` | NOSTROMO wordmark outer halo Shadow | `Shadow(color: Color(0x8000FF66), blurRadius: 30)` | glow-shadow | `NostromoTheme.edgeGlow` |
| `term/lib/src/ui/bus_sidebar.dart:1112` | _WordmarkScanlines — stripe cutting the NOSTROMO glyphs (CRT-only) | `class _WordmarkScanlines; instantiated as _WordmarkScanlines(gap: 7, t` | scanline-overlay | `usesScanlines (crt-only)` |
| `term/lib/src/ui/bus_sidebar.dart:1135` | _CrtOverlayPainter — scanline + top bloom band (CRT-only) _(value at :1149)_ | `class _CrtOverlayPainter (scanline drawRect step y+=3 @ line 1141, Col` | scanline-overlay | `NostromoTheme.edgeGlow` |
| `term/lib/src/ui/docking_panel.dart:306` | raw white in docking panel (Material chrome) | `color: Colors.white (line 306); backgroundColor: Colors.white (line 31` | color | `NostromoTheme.rule / panelAlt (neutral)` |
| `term/lib/src/ui/fleet_slots_dialog.dart:109` | dialog panel drop-glow BoxShadow | `BoxShadow(color: Color(0x6600FF66), blurRadius: 24)` | glow-shadow | `NostromoTheme.edgeGlow` |
| `term/lib/src/ui/help_sheet.dart:16` | lifted panel surface const _panel | `const _panel = Color(0xFF041F0E)` | color | `NostromoTheme.panel` |
| `term/lib/src/ui/help_sheet.dart:27` | modal scrim/barrier color | `barrierColor: Colors.black.withValues(alpha: 0.72)` | color | `NostromoTheme.rule / panelAlt (neutral)` |
| `term/lib/src/ui/mono_font.dart:16` | kMonoFontFamily — global monospace family | `const String kMonoFontFamily = 'Menlo';` | font | `displayFontFamily / type-scale` |
| `term/lib/src/ui/mono_font.dart:21` | kMonoFontFallback — ordered monospace fallback stack | `const List<String> kMonoFontFallback = <String>['DejaVu Sans Mono','Li` | font | `displayFontFamily / type-scale` |
| `term/lib/src/ui/transcript_view.dart:168` | transcript-reader ground const _bg (DIVERGENT ground) | `const _bg = Color(0xFF0A0E0C)` | color | `NostromoTheme.ground` |
| `term/lib/src/ui/transcript_view.dart:169` | reader card/panel surface const _card | `const _card = Color(0xFF0E1613)` | color | `NostromoTheme.panel` |
| `term/lib/src/ui/transcript_view.dart:170` | reader hairline rule const _line | `const _line = Color(0xFF14361F)` | color | `NostromoTheme.rule` |
| `term/lib/src/ui/transcript_view.dart:171` | primary reader ink const _ink | `const _ink = Color(0xFFDCEBE0)` | color | `NostromoTheme.textPrimary` |
| `term/lib/src/ui/transcript_view.dart:172` | secondary reader ink const _ink2 | `const _ink2 = Color(0xFFA9C4B2)` | color | `NostromoTheme.textDim` |
| `term/lib/src/ui/transcript_view.dart:276` | reader header bg (inline _panel literal, not const) | `color: Color(0xFF041F0E)` | color | `NostromoTheme.panel` |
| `term/lib/src/ui/transcript_view.dart:418` | expanded-input block bg (inline literal) | `color: Color(0xFF0B120E)` | color | `panel3 / groundReader` |
| `term/lib/src/ui/transcript_view.dart:431` | expanded-output block bg (inline literal) | `color: Color(0xFF080D0A)` | color | `panel3 / groundReader` |

---

## 5 · Cross-cutting facts the contract must capture

- **Palette duplication (the headline consolidation):** the phosphor palette is copy-pasted across **6 files** (see §1). One `NostromoTheme.crt` const replaces all copies. Grep anchors: `0xFF00FF66` ×6, `0xFF33CC55` ×5+dot, `0xFF1E7A38` ×5, `0xFFE5C100` ×4, `0xFF02160A` ×4, `0x6600FF66` ×2.
- **Glow model:** phosphor bloom is `Shadow(color: c.withValues(alpha: 0.6…0.55), blurRadius: g)` with a per-call strength; distinct `blurRadius` values in use = **{4, 6, 8, 10, 14, 24, 30}**. The token model needs a small glow scale + a `usesGlow` gate (LCARS/dark/light = off).
- **CRT overlay (crt-only decoration):** `bus_sidebar.dart:1135` `_CrtOverlayPainter` — black scanlines `alpha 0.10` every 3px + a top phosphor bloom gradient `#1A00FF66 → #0000FF66`; `_WordmarkScanlines` stripe over the wordmark. Gate entirely on `usesScanlines`.
- **Font roles:** today there is **one** mono stack (`mono_font.dart` `kMonoFontFamily='Menlo'` + Linux fallbacks), and the sidebar's emblem/rule geometry is **measured** against it (`_charWidth`). LCARS wants a **display face** (Antonio) — which must be a **bundled `pubspec` asset with a Linux-safe fallback** (do *not* depend on `google_fonts` runtime fetch; that reintroduces the exact proportional-fallback trap `mono_font.dart` exists to prevent). LCARS chrome should use **drawn** elbow frames, not the char-measured ASCII box, so it is decoupled from the mono measurement.
- **Motion:** confirmed `Timer`-driven (no `AnimationController.repeat()`); finite animations only (boot crawl, typewriter). A `reduced-motion` path via `MediaQuery.disableAnimations`.
- **Existing theme plumbing:** **none.** No `ThemeExtension`, no theme enum, no `InheritedWidget`/provider theme switch anywhere in `term/lib` today. The seam is greenfield.
- **Terminal palette:** `_termTheme` (`main.dart:359`) is a VS-Code-derived 23-slot `TerminalTheme` (foreground bumped to pure white for readability). It becomes `crt.terminalTheme` verbatim; `lcars.terminalTheme` = warm amber-on-black (fg #FFCC99 · bg #000000 · cursor #FF9933 · red #FF3355 · green #99CC99 · yellow #FFCC66 · blue #99CCFF · magenta #CC99CC · cyan #9999CC · white #FFCC99 (bright* lifted ~15%)); `dark`/`light` = neutral. **Keep it high-contrast/legible** — theming real tool output is an authenticity nicety that must not cost legibility (critique rec).

---

## 6 · Effort / PR breakdown (shared token contract FIRST)

| # | PR | Scope | Depends on | Notes |
|---|---|---|---|---|
| **0** | **Shared token contract** | `PLANS/nostromo-flag-bridge/design/theme-tokens.{md,json}` — the frozen semantic NAMES + 4 value-maps (`crt` = today's exact hexes, `lcars`, `dark`, `light`). | — | **Lands first.** Owned by the design lane; both the web console and the term copy their maps from it. This recon feeds it the CRT column. |
| **1** | **`theme.dart` seam + CRT parity** | Add `NostromoThemeId` + `NostromoTheme` ThemeExtension + the four consts; wire `MaterialApp.copyWith(extensions:[…])`; `ThemeController`/`NostromoThemeScope`; `term-settings.json` + `OBSERVER_TERM_THEME` env. **No widget migrated yet** — `crt` carries today's exact hexes. | 0 | Establishes the seam; zero visual change. |
| **2** | **Vertical slice (de-risk)** | Migrate **one** widget (e.g. the sidebar wordmark cell or a help-sheet row) to read tokens, in **both** `crt` and `lcars`; prove `crt` is pixel-identical to today. | 1 | The critique's key rec — converts "provably swappable" from claim to proof at low cost before the bulk migration. |
| **3** | **Migrate sidebar (4.A)** | Replace `bus_sidebar.dart` + `nostromo_art.dart` consts/glow with token reads; gate `_CrtOverlayPainter`/`_WordmarkScanlines` on `usesScanlines`; add drawn LCARS elbow/divider primitives. | 1,2 | Largest surface; the glow helper `_style` becomes token-driven. |
| **4** | **Migrate shell + terminal (4.B)** | `_termTheme` → per-skin `terminalTheme`; `TerminalView(theme: t.terminalTheme)`; `_borderColor` → `railColor(role)`; launch screen + `_ShortcutBar` + dock icons → tokens. | 1,2 | Wire-frozen: `role` only picks the display hue. |
| **5** | **Migrate chrome + dialogs (4.C/4.D)** | `activity_banner`, `help_sheet`, `docking_panel`, `fleet_slots_dialog`, `layout_picker` (style the PICK-row `TextField`), `transcript_view` (readable-ink tokens). | 1,2 | Deletes the 6× duplicated palettes. |
| **6** | **LCARS skin + fonts + picker polish** | Fill `NostromoTheme.lcars` (+ `dark`/`light`); bundle **Antonio** in `pubspec` with Linux-safe fallback; drawn elbow frames; pickers (help-sheet/launch/sidebar/`⌘Y`); reduced-motion. | 3,4,5 | The visible LCARS look; integration_test both-skins parity. |

**Sequencing rationale:** PR 0 freezes names (the only cross-surface break risk); PR 1 is a pure-additive seam with zero visual change; PR 2 proves the swap before the bulk; PRs 3–5 are mechanical const→token migrations that can parallelize once the seam exists; PR 6 is the actual LCARS skin. Verify PR 6 with a native `integration_test` capturing `crt` **and** `lcars` (both-halves: CRT unchanged AND LCARS renders), per the standing Flutter-e2e rule.

---

## 7 · Risks & reconciliation (from the design critique + this code map)

1. **Token-name divergence is the real risk (critique top-risk).** The three design deliverables currently name the tokens three different ways (`NostromoTokens` vs `NostromoTheme`; `--phos*`/`--accent` vs `--text-*`/`--accent-N`; `railXo`/`edgeGlow` not in the foundation set). "One shared contract" is only true once **PR 0 freezes one literal name set** used verbatim by both the CSS custom properties and the Dart fields. **This recon deliberately maps code→token *family*, not a final name** — the freeze is PR 0's job.
2. **Line drift vs the spec.** The spec cites `_termTheme:357` / `_borderColor:2182`; this clone's real lines are **359 / 2206**. All 193 citations here are ground-truthed against the current tree — the build lane should trust this map's lines, and re-verify anchors right before editing (fast-moving multi-clone repo).
3. **Font trap (critique top-risk).** `google_fonts` default = runtime CDN fetch → offline dev box silently falls back to a proportional sans, collapsing the LCARS display face — the exact failure `mono_font.dart` documents, now on the display font. **Bundle Antonio as a `pubspec` asset** with a documented Linux-safe fallback; keep the smallest tabular numerics on the mono stack.
4. **Terminal legibility.** Keep `lcars.terminalTheme` high-contrast and near-standard ANSI; theme only the chrome. Floor the display-font size ≥11–12px.
5. **Density + colourblindness.** LCARS elbows/rails must not crowd the pty columns (thin/collapsible rail; cap frame thickness) and every status must be `colour + text label + shape` — never a warm-orange hue alone (the near-adjacent oranges collide).
6. **CRT stays a first-class skin, not a fallback.** `crt` is the default and must remain byte-identical to today post-migration (PR 2 proves it).

---

## 8 · Provenance

- **Code map:** a 5-surface survey + adversarial-verify Workflow over `term/lib`, then a mechanical byte-for-byte re-check of every cited `file:line` against this clone's source (217 findings; the 2 "shifted" rows point at a construct's declaration line where the hex sits a few lines in — e.g. `_termTheme` decl `main.dart:359`, green slot `:365` — both correct).
- **Design authority:** `PLANS/nostromo-flag-bridge/design/lcars-design-spec.json` (`designs[0..3]` + `critique`; `buildable_flutter: true`, `crt_swap_ok: true`).
- **Design language:** `PLANS/nostromo-flag-bridge/design/flag-bridge-console-mockup.html` (the validated fleet-console layout; already ships a crt/dark/light toggle — LCARS is the 4th theme).
- **Wire freeze:** `controller`/`worker` serde values, `?role=`, `layouts.json`, audit rows are untouched. `role` selects `railXo`/`railCrew` display hue only.
