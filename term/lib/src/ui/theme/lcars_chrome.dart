/// LCARS chrome for the term (OP-4 PR-2) — the full-bleed Okudagram frame that
/// wraps a pane's terminal + sidebar when the `lcars` skin is active. Built on
/// the NostromoTokens seam (#313): colours/fonts come from the active tokens, so
/// this is only ever mounted when nostromoSkin == NostromoSkin.lcars.
///
/// Authentic-LCARS cues: pure-black ground (no dead margins — full-bleed), a
/// left button RAIL of rounded pill blocks, a top HEADER SWEEP that turns the
/// rail into a horizontal bar via a fat rounded ELBOW, a colour-coded TERMINAL
/// WELL frame (the embedded terminal stays a real terminal — near-standard
/// ANSI, never re-skinned), a FOOTER RIBBON, and a DIRECTIVE cell. Display type
/// is Antonio (bundled variable font). Status uses distinct hue FAMILIES + text
/// labels (LCARS has no green): anakiwa=online, orange=active, gold=stale,
/// grey-violet=dark, red=alert.
///
/// Wire values controller/worker are FROZEN — `isController` only picks the
/// display rail hue (orange/gold for the XO, mariner blue for Crew).
library;

import 'package:flutter/material.dart';

import 'nostromo_tokens.dart';

/// Antonio display text (bundled variable font; weight via FontVariation). Falls
/// back through a condensed/sans stack so a missing face never breaks layout.
TextStyle lcarsText({
  double size = 14,
  double weight = 500,
  Color? color,
  double letterSpacing = 1.4,
  double height = 1.0,
}) {
  return TextStyle(
    fontFamily: nostromoTokens.fontDisplay, // 'Antonio' under the lcars skin
    fontFamilyFallback: const [
      'Antonio',
      'Oswald',
      'Roboto Condensed',
      'Arial Narrow',
      'sans-serif',
    ],
    fontVariations: [FontVariation('wght', weight)],
    fontSize: size,
    color: color,
    letterSpacing: letterSpacing,
    height: height,
  );
}

/// One entry in the left button rail (mirrors the CRT _ShortcutBar hints).
class LcarsRailItem {
  final String keys;
  final String label;
  const LcarsRailItem(this.keys, this.label);
}

/// A filled LCARS pill (fully-rounded ends, black label — authentic on-accent).
class LcarsPillButton extends StatelessWidget {
  final String label;
  final Color color;
  final Color onColor;
  final double height;
  final double fontSize;
  final Alignment align;
  const LcarsPillButton({
    super.key,
    required this.label,
    required this.color,
    required this.onColor,
    this.height = 34,
    this.fontSize = 12,
    this.align = Alignment.centerRight,
  });

  @override
  Widget build(BuildContext context) {
    return Container(
      height: height,
      alignment: align,
      padding: const EdgeInsets.symmetric(horizontal: 12),
      decoration: BoxDecoration(
        color: color,
        borderRadius: BorderRadius.circular(height / 2),
      ),
      child: Text(
        label.toUpperCase(),
        maxLines: 1,
        overflow: TextOverflow.clip,
        style: lcarsText(size: fontSize, weight: 600, color: onColor),
      ),
    );
  }
}

/// The full-bleed LCARS pane frame. `content` is the pane's terminal + sidebar.
class LcarsPaneScaffold extends StatelessWidget {
  final bool isController;
  final String callsign;
  final String subtitle;
  final String? directive;
  final String statusLabel;
  final Color statusColor;
  final bool held;
  final List<LcarsRailItem> hints;
  final Widget content;

  const LcarsPaneScaffold({
    super.key,
    required this.isController,
    required this.callsign,
    required this.subtitle,
    required this.directive,
    required this.statusLabel,
    required this.statusColor,
    required this.held,
    required this.hints,
    required this.content,
  });

  static const double _railW = 128;
  static const double _headerH = 64;
  static const double _footerH = 40;
  static const double _gap = 6;

  @override
  Widget build(BuildContext context) {
    final t = nostromoTokens;
    final rail = t.railColor(isController: isController);
    // Full-bleed black ground; every band fills so there are no dead margins.
    return Container(
      color: t.ground,
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.stretch,
        children: [
          _LcarsHeaderSweep(
            railColor: rail,
            barColor: t.accent3,
            railW: _railW,
            height: _headerH,
            callsign: callsign,
            subtitle: subtitle,
            textColor: t.text,
            onAccent: t.onAccent,
          ),
          const SizedBox(height: _gap),
          Expanded(
            child: Row(
              crossAxisAlignment: CrossAxisAlignment.stretch,
              children: [
                SizedBox(
                  width: _railW,
                  child: _LcarsButtonRail(
                    hints: hints,
                    railColor: rail,
                    altColor: t.accent2,
                    goldColor: t.accent3,
                    onAccent: t.onAccent,
                  ),
                ),
                const SizedBox(width: _gap),
                Expanded(
                  child: Column(
                    crossAxisAlignment: CrossAxisAlignment.stretch,
                    children: [
                      if (directive != null && directive!.trim().isNotEmpty)
                        _LcarsDirectiveCell(
                          text: directive!,
                          eyebrowColor: t.accent2,
                          textColor: t.text,
                          onAccent: t.onAccent,
                        ),
                      Expanded(
                        child: _LcarsTerminalWell(
                          frameColor: rail,
                          ground: t.ground,
                          child: content,
                        ),
                      ),
                    ],
                  ),
                ),
              ],
            ),
          ),
          const SizedBox(height: _gap),
          _LcarsFooterRibbon(
            railColor: rail,
            height: _footerH,
            railW: _railW,
            gap: _gap,
            statusLabel: statusLabel,
            statusColor: statusColor,
            held: held,
            onAccent: t.onAccent,
            textColor: t.text,
          ),
        ],
      ),
    );
  }
}

/// Header: the elbow (rail-coloured, big rounded top-left) turning into a golden
/// sweep bar carrying the callsign + subtitle.
class _LcarsHeaderSweep extends StatelessWidget {
  final Color railColor;
  final Color barColor;
  final Color textColor;
  final Color onAccent;
  final double railW;
  final double height;
  final String callsign;
  final String subtitle;
  const _LcarsHeaderSweep({
    required this.railColor,
    required this.barColor,
    required this.textColor,
    required this.onAccent,
    required this.railW,
    required this.height,
    required this.callsign,
    required this.subtitle,
  });

  @override
  Widget build(BuildContext context) {
    return SizedBox(
      height: height,
      child: Row(
        crossAxisAlignment: CrossAxisAlignment.stretch,
        children: [
          // The elbow: fat rail-coloured corner. Big top-left radius sweeps into
          // the rail below; a smaller bottom-right radius throats toward content.
          SizedBox(
            width: railW,
            child: Container(
              decoration: BoxDecoration(
                color: railColor,
                borderRadius: const BorderRadius.only(
                  topLeft: Radius.circular(38),
                  bottomRight: Radius.circular(20),
                ),
              ),
              alignment: Alignment.bottomRight,
              padding: const EdgeInsets.only(right: 10, bottom: 8),
              child: Text('LCARS',
                  style: lcarsText(size: 11, weight: 700, color: onAccent)),
            ),
          ),
          const SizedBox(width: 6),
          // The sweep bar: gold, rounded right end, callsign + subtitle.
          Expanded(
            child: Container(
              decoration: BoxDecoration(
                color: barColor,
                borderRadius: const BorderRadius.only(
                  topRight: Radius.circular(20),
                  bottomRight: Radius.circular(20),
                ),
              ),
              padding: const EdgeInsets.symmetric(horizontal: 16),
              alignment: Alignment.centerLeft,
              child: Row(
                children: [
                  Flexible(
                    child: Text(
                      callsign.toUpperCase(),
                      maxLines: 1,
                      overflow: TextOverflow.ellipsis,
                      style: lcarsText(size: 26, weight: 700, color: onAccent),
                    ),
                  ),
                  const SizedBox(width: 14),
                  Text(
                    subtitle.toUpperCase(),
                    maxLines: 1,
                    overflow: TextOverflow.clip,
                    style: lcarsText(size: 12, weight: 500, color: onAccent),
                  ),
                ],
              ),
            ),
          ),
        ],
      ),
    );
  }
}

/// The left rail: stacked rounded pill blocks (the CRT shortcut hints, LCARS'd).
class _LcarsButtonRail extends StatelessWidget {
  final List<LcarsRailItem> hints;
  final Color railColor;
  final Color altColor;
  final Color goldColor;
  final Color onAccent;
  const _LcarsButtonRail({
    required this.hints,
    required this.railColor,
    required this.altColor,
    required this.goldColor,
    required this.onAccent,
  });

  @override
  Widget build(BuildContext context) {
    // Cycle three LCARS hues so the rail reads as an Okudagram, not one bar.
    final hues = [railColor, goldColor, altColor];
    final pills = <Widget>[];
    for (var i = 0; i < hints.length; i++) {
      pills.add(Padding(
        padding: const EdgeInsets.only(bottom: 4),
        child: LcarsPillButton(
          label: hints[i].label,
          color: hues[i % hues.length],
          onColor: onAccent,
          height: 32,
          fontSize: 11,
        ),
      ));
    }
    return Column(
      crossAxisAlignment: CrossAxisAlignment.stretch,
      children: [
        ...pills,
        // A long tail block fills the rest of the rail (authentic LCARS).
        Expanded(
          child: Container(
            margin: const EdgeInsets.only(top: 2),
            decoration: BoxDecoration(
              color: railColor,
              borderRadius: const BorderRadius.only(
                bottomLeft: Radius.circular(20),
              ),
            ),
          ),
        ),
      ],
    );
  }
}

/// The terminal well: a colour-coded LCARS frame on the top + left edges of the
/// content, leaving the embedded terminal a real terminal on black.
class _LcarsTerminalWell extends StatelessWidget {
  final Color frameColor;
  final Color ground;
  final Widget child;
  const _LcarsTerminalWell({
    required this.frameColor,
    required this.ground,
    required this.child,
  });

  @override
  Widget build(BuildContext context) {
    return Container(
      color: frameColor,
      padding: const EdgeInsets.only(left: 5, top: 5),
      child: Container(color: ground, child: child),
    );
  }
}

/// The directive cell (LCARS activity banner): an eyebrow pill + the directive.
class _LcarsDirectiveCell extends StatelessWidget {
  final String text;
  final Color eyebrowColor;
  final Color textColor;
  final Color onAccent;
  const _LcarsDirectiveCell({
    required this.text,
    required this.eyebrowColor,
    required this.textColor,
    required this.onAccent,
  });

  @override
  Widget build(BuildContext context) {
    return Padding(
      padding: const EdgeInsets.only(bottom: 5),
      child: Row(
        crossAxisAlignment: CrossAxisAlignment.center,
        children: [
          LcarsPillButton(
            label: 'DIRECTIVE',
            color: eyebrowColor,
            onColor: onAccent,
            height: 26,
            fontSize: 10,
            align: Alignment.center,
          ),
          const SizedBox(width: 10),
          Expanded(
            child: Text(
              text,
              maxLines: 1,
              overflow: TextOverflow.ellipsis,
              style: lcarsText(size: 14, weight: 500, color: textColor),
            ),
          ),
        ],
      ),
    );
  }
}

/// The footer ribbon: a status pill (hue + label) and a long rail-coloured bar.
class _LcarsFooterRibbon extends StatelessWidget {
  final Color railColor;
  final Color statusColor;
  final Color onAccent;
  final Color textColor;
  final double height;
  final double railW;
  final double gap;
  final String statusLabel;
  final bool held;
  const _LcarsFooterRibbon({
    required this.railColor,
    required this.statusColor,
    required this.onAccent,
    required this.textColor,
    required this.height,
    required this.railW,
    required this.gap,
    required this.statusLabel,
    required this.held,
  });

  @override
  Widget build(BuildContext context) {
    return SizedBox(
      height: height,
      child: Row(
        crossAxisAlignment: CrossAxisAlignment.stretch,
        children: [
          // The footer elbow foot (rounded bottom-left) under the rail.
          SizedBox(
            width: railW,
            child: Container(
              decoration: BoxDecoration(
                color: railColor,
                borderRadius: const BorderRadius.only(
                  bottomLeft: Radius.circular(38),
                  topRight: Radius.circular(20),
                ),
              ),
            ),
          ),
          SizedBox(width: gap),
          // Status pill: distinct hue family + a text label (colour-blind safe).
          LcarsPillButton(
            label: held ? 'HELD' : statusLabel,
            color: held ? statusColor : statusColor,
            onColor: onAccent,
            height: height,
            fontSize: 12,
            align: Alignment.center,
          ),
          SizedBox(width: gap),
          Expanded(
            child: Container(
              decoration: BoxDecoration(
                color: railColor,
                borderRadius: const BorderRadius.only(
                  topRight: Radius.circular(20),
                  bottomRight: Radius.circular(20),
                ),
              ),
            ),
          ),
        ],
      ),
    );
  }
}
