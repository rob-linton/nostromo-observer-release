/// CURRENT DIRECTIVE — a full-width retro-CRT strip above the terminal that
/// narrates, in clear English wrapped in Nostromo phrasing, what this pane is
/// currently working on. Source: the latest PROMPT submitted to the pane
/// (orchestrator-injected or human-typed, captured in main.dart), with the
/// orchestrator's per-pane `topic` from the bus roster as the fallback. The
/// text only changes on a new prompt, so the typewriter reveals once then holds.
///
/// If the directive is too long to fit, it MARQUEE-scrolls once every couple of
/// minutes (and shortly after a new long directive) to reveal the full text,
/// then settles back to the start. Deliberately a one-shot scroll per cycle —
/// NOT a forever-repeating animation — so the term still idles between sweeps.
library;

import 'dart:async';

import 'package:flutter/material.dart';

import 'bus_sidebar.dart' show BusSidebarModel;
import 'mono_font.dart';
import 'theme/nostromo_tokens.dart';

// Phosphor palette — sourced from the active skin's NostromoTokens (PR-1, OP-4);
// crt carries today's exact values, so this is byte-identical.
NostromoTokens get _tk => nostromoTokens;
Color get _bg => _tk.ground;
Color get _bright => _tk.accent1;
Color get _dim => _tk.textDim;

const _flavorLabels = [
  'CURRENT DIRECTIVE',
  'CREW ACTIVITY LOG',
  'MU/TH/UR ANALYSIS',
  'WORKING ORDER',
];

/// How often to auto-scroll a too-long directive to reveal the full text.
const _scrollInterval = Duration(minutes: 2);

class ActivityBanner extends StatefulWidget {
  /// The latest prompt submitted to this pane (already prompt-derived).
  final String directive;
  final BusSidebarModel model;
  const ActivityBanner(
      {super.key, required this.directive, required this.model});

  @override
  State<ActivityBanner> createState() => _ActivityBannerState();
}

class _ActivityBannerState extends State<ActivityBanner>
    with TickerProviderStateMixin {
  late final AnimationController _type; // typewriter reveal (one-shot per change)
  late final AnimationController _scroll; // marquee sweep (one-shot per cycle)
  Timer? _scrollTimer; // periodic auto-scroll trigger
  Timer? _initialSweepTimer; // early sweep after a new long directive
  Timer? _holdTimer; // pause-at-end before scrolling back
  String _shown = '';
  int _flavor = 0;
  double _overflow = 0; // px the value exceeds its box (cached from layout)

  @override
  void initState() {
    super.initState();
    _type = AnimationController(
        vsync: this, duration: const Duration(milliseconds: 700));
    _scroll = AnimationController(vsync: this);
    _shown = _resolve();
    _type.value = 1.0;
    // Periodic, low-frequency: fire a single sweep if the text overflows. Idle
    // (no animation pump) between sweeps.
    _scrollTimer = Timer.periodic(_scrollInterval, (_) => _maybeScroll());
    widget.model.addListener(_onModel);
  }

  void _onModel() {
    if (mounted) _maybeRetype();
  }

  @override
  void didUpdateWidget(ActivityBanner old) {
    super.didUpdateWidget(old);
    if (old.directive != widget.directive) _maybeRetype();
  }

  void _maybeRetype() {
    final next = _resolve();
    if (next == _shown) return;
    setState(() {
      _shown = next;
      _flavor = (_flavor + 1) % _flavorLabels.length;
    });
    _scroll.stop();
    _scroll.value = 0; // reset marquee to the start for the new text
    final reduceMotion = MediaQuery.maybeOf(context)?.disableAnimations ?? false;
    if (reduceMotion) {
      _type.value = 1.0;
    } else {
      _type.forward(from: 0).then((_) {
        // Give a new long directive an early sweep instead of waiting ~2 min.
        if (!mounted) return;
        _initialSweepTimer?.cancel();
        _initialSweepTimer = Timer(const Duration(seconds: 2), _maybeScroll);
      });
    }
  }

  /// One there-and-back marquee sweep, if the text overflows and we're idle.
  void _maybeScroll() {
    if (!mounted || _overflow <= 1 || _scroll.isAnimating || _type.isAnimating) {
      return;
    }
    if (MediaQuery.maybeOf(context)?.disableAnimations ?? false) return;
    // Speed: ~one second per ~70px of overflow, clamped to a sane range.
    final ms = (_overflow * 14).round().clamp(3000, 14000);
    _scroll.duration = Duration(milliseconds: ms);
    _scroll.forward(from: 0).then((_) {
      if (!mounted) return;
      // Hold at the end so the tail is readable, then SNAP back to the start —
      // do NOT reverse (sliding the text rightward reads as scrolling the wrong
      // way). All visible motion is a single leftward reveal, like a ticker.
      _holdTimer?.cancel();
      _holdTimer = Timer(const Duration(milliseconds: 1400), () {
        if (mounted && _scroll.value == 1.0) _scroll.value = 0;
      });
    });
  }

  /// Latest prompt (primary) → orchestrator topic (fallback) → standing by.
  String _resolve() {
    final directive = _clean(widget.directive);
    if (directive.isNotEmpty) return directive;
    final topic = _clean(_selfTopic());
    if (topic.isNotEmpty) return topic;
    return 'STANDING BY — AWAITING ORDERS';
  }

  String _selfTopic() {
    final m = widget.model;
    for (final e in m.roster) {
      if (e.paneId == m.selfPaneId) return e.topic;
    }
    return '';
  }

  static String _clean(String s) {
    var out = s.replaceAll(RegExp(r'\s+'), ' ').trim();
    if (out.length > 400) out = '${out.substring(0, 399)}…';
    return out;
  }

  @override
  void dispose() {
    widget.model.removeListener(_onModel);
    _scrollTimer?.cancel();
    _initialSweepTimer?.cancel();
    _holdTimer?.cancel();
    _type.dispose();
    _scroll.dispose();
    super.dispose();
  }

  // The marquee re-runs this every animation frame; the text is constant for
  // the whole scroll sweep, so cache the last measurement. The painter is
  // disposed (it was leaked once per frame before).
  String? _measuredText;
  double _measuredWidth = 0;

  double _measureWidth(String text, TextStyle style) {
    if (text == _measuredText) return _measuredWidth;
    final tp = TextPainter(
      text: TextSpan(text: text, style: style),
      maxLines: 1,
      textDirection: TextDirection.ltr,
    )..layout();
    _measuredWidth = tp.width;
    tp.dispose();
    _measuredText = text;
    return _measuredWidth;
  }

  @override
  Widget build(BuildContext context) {
    final valueStyle = _style(_bright);
    return RepaintBoundary(
      child: Container(
        width: double.infinity,
        color: _bg,
        padding: const EdgeInsets.symmetric(horizontal: 10, vertical: 4),
        child: AnimatedBuilder(
          animation: Listenable.merge([_type, _scroll]),
          builder: (_, _) {
            final n = (_shown.length * _type.value).round();
            final value = _shown.substring(0, n.clamp(0, _shown.length));
            final caret = _type.isAnimating ? '▮' : '';
            return Row(
              crossAxisAlignment: CrossAxisAlignment.center,
              children: [
                Text('MU/TH/UR ▸ ${_flavorLabels[_flavor]} — ',
                    maxLines: 1, softWrap: false, style: _style(_dim)),
                Expanded(
                  child: ClipRect(
                    child: LayoutBuilder(
                      builder: (ctx, c) {
                        final text = value + caret;
                        final w = _measureWidth(text, valueStyle);
                        _overflow = (w - c.maxWidth).clamp(0, double.infinity);
                        final dx = -_overflow * Curves.easeInOut.transform(_scroll.value);
                        return Align(
                          alignment: Alignment.centerLeft,
                          child: Transform.translate(
                            offset: Offset(dx, 0),
                            child: Text(text,
                                maxLines: 1,
                                softWrap: false,
                                overflow: TextOverflow.visible,
                                style: valueStyle),
                          ),
                        );
                      },
                    ),
                  ),
                ),
              ],
            );
          },
        ),
      ),
    );
  }

  TextStyle _style(Color c) => TextStyle(
        fontFamily: kMonoFontFamily,
        fontFamilyFallback: kMonoFontFallback,
        fontSize: 12,
        color: c,
        shadows: [Shadow(color: c.withValues(alpha: 0.55), blurRadius: 4)],
      );
}
