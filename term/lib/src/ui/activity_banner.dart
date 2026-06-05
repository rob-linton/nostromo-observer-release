/// CURRENT DIRECTIVE — a full-width retro-CRT strip above the terminal that
/// narrates, in clear English wrapped in Nostromo phrasing, what this pane is
/// currently working on. Source: the latest PROMPT submitted to the pane
/// (orchestrator-injected or human-typed, captured in main.dart), with the
/// orchestrator's per-pane `topic` from the bus roster as the fallback. The
/// text only changes on a new prompt, so the typewriter reveals once then holds.
library;

import 'package:flutter/material.dart';

import 'bus_sidebar.dart' show BusSidebarModel;

const _bg = Color(0xFF02160A);
const _bright = Color(0xFF00FF66);
const _base = Color(0xFF33CC55);
const _dim = Color(0xFF1E7A38);

const _flavorLabels = [
  'CURRENT DIRECTIVE',
  'CREW ACTIVITY LOG',
  'MU/TH/UR ANALYSIS',
  'WORKING ORDER',
];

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
    with SingleTickerProviderStateMixin {
  late final AnimationController _type;
  String _shown = '';
  int _flavor = 0;

  @override
  void initState() {
    super.initState();
    _type = AnimationController(
        vsync: this, duration: const Duration(milliseconds: 700));
    widget.model.addListener(_onModel);
    _shown = _resolve();
    _type.value = 1.0;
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
    final reduceMotion = MediaQuery.maybeOf(context)?.disableAnimations ?? false;
    if (reduceMotion) {
      _type.value = 1.0;
    } else {
      _type.forward(from: 0);
    }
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
    if (out.length > 160) out = '${out.substring(0, 159)}…';
    return out;
  }

  @override
  void dispose() {
    widget.model.removeListener(_onModel);
    _type.dispose();
    super.dispose();
  }

  @override
  Widget build(BuildContext context) {
    return RepaintBoundary(
      child: Container(
        width: double.infinity,
        color: _bg,
        padding: const EdgeInsets.symmetric(horizontal: 10, vertical: 4),
        child: AnimatedBuilder(
          animation: _type,
          builder: (_, _) {
            final n = (_shown.length * _type.value).round();
            final shown = _shown.substring(0, n.clamp(0, _shown.length));
            final caret = _type.isAnimating ? '▮' : '';
            return RichText(
              maxLines: 1,
              overflow: TextOverflow.ellipsis,
              text: TextSpan(
                style: _style(_base),
                children: [
                  TextSpan(text: 'MU/TH/UR ▸ ', style: _style(_dim)),
                  TextSpan(
                      text: '${_flavorLabels[_flavor]} — ', style: _style(_dim)),
                  TextSpan(text: shown, style: _style(_bright)),
                  TextSpan(text: caret, style: _style(_bright)),
                ],
              ),
            );
          },
        ),
      ),
    );
  }

  TextStyle _style(Color c) => TextStyle(
        fontFamily: 'Menlo',
        fontSize: 12,
        color: c,
        shadows: [Shadow(color: c.withValues(alpha: 0.55), blurRadius: 4)],
      );
}
