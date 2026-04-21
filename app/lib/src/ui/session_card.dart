import 'dart:async';

import 'package:flutter/cupertino.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';
import 'package:macos_ui/macos_ui.dart';

import '../data/models/session.dart';
import '../state/grid_layout.dart';
import '../state/hidden_sessions.dart';
import '../state/providers.dart';
import 'common/prompt_line.dart';
import 'common/relative_time.dart';
import 'common/state_indicator.dart';

/// A session tile rendered inside a grid cell.
///
/// Gesture map:
///   * long-press → start drag (initiated by the enclosing `LongPressDraggable`
///     in `SessionGrid`; this widget just renders)
///   * double-tap → surface the terminal for this session
///
/// Alerts pulse the tile for 5 s and auto-dismiss. A small yellow corner dot
/// also appears on alert and persists past the pulse, to catch your eye when
/// you return to the desk; it clears when the app gets pointer focus again
/// (see `stickyAlertCwdsProvider`).
///
/// Each tile displays:
///   * header: state dot, cwd basename, state label, relative time
///   * headline: first user prompt since the last conversation reset (bold)
///   * tool row: current tool name (if any)
///   * scrollable prompt history (regular prompts + slash commands) below,
///     newest-first, excluding the headline duplicate
class SessionCard extends ConsumerWidget {
  final Session session;
  const SessionCard({super.key, required this.session});

  @override
  Widget build(BuildContext context, WidgetRef ref) {
    // Grid collapses multiple sessions per `cwd` to the freshest one; match
    // on cwd so the visible card pulses when any session in its project
    // beeps.
    final alerting = ref.watch(cardAlertingProvider(session.cwd));
    final sticky = ref.watch(stickyAlertCwdsProvider).contains(session.cwd);
    final theme = MacosTheme.of(context);
    final reduceMotion = MediaQuery.of(context).disableAnimations;

    final card = Container(
      decoration: BoxDecoration(
        color: theme.canvasColor,
        borderRadius: BorderRadius.circular(8),
        border: Border.all(color: theme.dividerColor, width: 0.5),
      ),
      padding: const EdgeInsets.all(12),
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          _header(context, ref, theme),
          const SizedBox(height: 8),
          _headline(theme),
          const SizedBox(height: 6),
          _toolRow(theme),
          const SizedBox(height: 6),
          Expanded(child: _promptHistory(theme)),
        ],
      ),
    );

    final cardWithMarker = Stack(
      clipBehavior: Clip.none,
      children: [
        card,
        if (sticky)
          const Positioned(top: 4, right: 4, child: _StickyAttentionDot()),
      ],
    );

    return GestureDetector(
      behavior: HitTestBehavior.opaque,
      onDoubleTap: () => _surface(ref),
      child: _AlertPulse(
        pulsing: alerting && !reduceMotion,
        borderRadius: BorderRadius.circular(8),
        child: cardWithMarker,
      ),
    );
  }

  void _surface(WidgetRef ref) {
    unawaited(ref.read(apiClientProvider).surfaceSession(session.sessionId));
  }

  Widget _header(BuildContext context, WidgetRef ref, MacosThemeData theme) {
    final cwdName = _lastPathSegment(session.cwd);
    final past = session.state.isPastTense;
    final labelColor = past
        ? session.state.color.withValues(alpha: 0.5)
        : session.state.color;
    return Row(
      crossAxisAlignment: CrossAxisAlignment.center,
      children: [
        StateIndicator(state: session.state, dim: past),
        const SizedBox(width: 8),
        Expanded(
          child: MacosTooltip(
            message: session.cwd,
            child: Text(
              cwdName,
              maxLines: 1,
              overflow: TextOverflow.ellipsis,
              style: theme.typography.headline.copyWith(fontSize: 13),
            ),
          ),
        ),
        const SizedBox(width: 6),
        Text(
          session.state.label,
          style: theme.typography.caption1.copyWith(
            color: labelColor,
            fontWeight: FontWeight.w600,
          ),
        ),
        const SizedBox(width: 6),
        RelativeTime(epochSecs: session.lastEventAt),
        const SizedBox(width: 6),
        _HeaderIconButton(
          icon: CupertinoIcons.arrow_up_right_square,
          tooltip: 'Raise the claude window',
          onTap: () => _surface(ref),
        ),
        const SizedBox(width: 4),
        _HeaderIconButton(
          icon: CupertinoIcons.xmark_circle,
          tooltip: 'Return to tray',
          onTap: () =>
              ref.read(gridLayoutProvider.notifier).unplace(session.cwd),
        ),
        const SizedBox(width: 4),
        _HeaderIconButton(
          icon: CupertinoIcons.eye_slash,
          tooltip: 'Hide until next activity',
          onTap: () {
            ref.read(hiddenSessionsProvider.notifier).hide(session.sessionId);
          },
        ),
      ],
    );
  }

  /// First prompt since the last conversation reset — the "topic" line.
  /// Falls back to the full cwd path (dim) when no headline exists yet.
  Widget _headline(MacosThemeData theme) {
    final h = session.headline;
    if (h == null || h.isEmpty) {
      return Text(
        session.cwd,
        maxLines: 1,
        overflow: TextOverflow.ellipsis,
        style: theme.typography.body.copyWith(
          fontSize: 12,
          fontFamily: 'Menlo',
          color: theme.typography.body.color?.withValues(alpha: 0.5),
          fontStyle: FontStyle.italic,
        ),
      );
    }
    final single = h.replaceAll(RegExp(r'\s+'), ' ').trim();
    return MacosTooltip(
      message: h,
      child: Text(
        single,
        maxLines: 2,
        overflow: TextOverflow.ellipsis,
        style: theme.typography.body.copyWith(
          fontSize: 13,
          fontWeight: FontWeight.w700,
        ),
      ),
    );
  }

  Widget _toolRow(MacosThemeData theme) {
    final tool = session.currentTool;
    if (tool == null || tool.isEmpty) return const SizedBox.shrink();
    return Row(
      children: [
        Text(
          'Tool: ',
          style: theme.typography.caption1.copyWith(
            color: theme.typography.caption1.color?.withValues(alpha: 0.7),
          ),
        ),
        Expanded(
          child: Text(
            tool,
            maxLines: 1,
            overflow: TextOverflow.ellipsis,
            style: theme.typography.body.copyWith(
              fontSize: 11,
              fontFamily: 'Menlo',
            ),
          ),
        ),
      ],
    );
  }

  /// Full prompt history below the headline. The headline is already rendered
  /// bold above, so any prompt whose text matches it is skipped here. The list
  /// scrolls when it overflows the tile.
  Widget _promptHistory(MacosThemeData theme) {
    final headline = session.headline;
    final items = [
      for (final p in session.lastPrompts)
        if (headline == null || p.prompt != headline) p,
    ];
    if (items.isEmpty) return const SizedBox.shrink();
    return ListView.builder(
      padding: EdgeInsets.zero,
      itemCount: items.length,
      itemBuilder: (_, i) => PromptLine(text: items[i].prompt),
    );
  }

  static String _lastPathSegment(String path) {
    if (path.isEmpty) return '(unknown)';
    final trimmed = path.endsWith('/')
        ? path.substring(0, path.length - 1)
        : path;
    final i = trimmed.lastIndexOf('/');
    return i < 0 ? trimmed : trimmed.substring(i + 1);
  }
}

class _HeaderIconButton extends StatelessWidget {
  final IconData icon;
  final String tooltip;
  final VoidCallback onTap;
  const _HeaderIconButton({
    required this.icon,
    required this.tooltip,
    required this.onTap,
  });

  @override
  Widget build(BuildContext context) {
    return MacosTooltip(
      message: tooltip,
      child: GestureDetector(
        behavior: HitTestBehavior.opaque,
        onTap: onTap,
        child: MouseRegion(
          cursor: SystemMouseCursors.click,
          child: Container(
            width: 20,
            height: 20,
            alignment: Alignment.center,
            decoration: BoxDecoration(
              color: MacosColors.systemGrayColor.withValues(alpha: 0.15),
              shape: BoxShape.circle,
            ),
            child: MacosIcon(icon, size: 11),
          ),
        ),
      ),
    );
  }
}

/// Tiny persistent yellow dot sitting in the card's top-right corner. Survives
/// the pulse so a returning user can still tell which card beeped; cleared on
/// next pointer event in the window (handled at the shell level).
class _StickyAttentionDot extends StatelessWidget {
  const _StickyAttentionDot();

  @override
  Widget build(BuildContext context) {
    const yellow = Color(0xFFFFCC00);
    return Container(
      width: 9,
      height: 9,
      decoration: BoxDecoration(
        shape: BoxShape.circle,
        color: yellow,
        boxShadow: [
          BoxShadow(
            color: yellow.withValues(alpha: 0.55),
            blurRadius: 4,
            spreadRadius: 0.5,
          ),
        ],
      ),
    );
  }
}

/// Bright yellow halo + bold border that breathes for as long as `pulsing`
/// is true. The 5 s lifetime is owned by `AlertingNotifier.pulseDuration`,
/// which flips `pulsing` back to false. The halo is drawn as a Stack
/// overlay positioned slightly outside the card so it sits on top of (and
/// around) the card's own border instead of being painted underneath it.
class _AlertPulse extends StatefulWidget {
  final bool pulsing;
  final BorderRadius borderRadius;
  final Widget child;
  const _AlertPulse({
    required this.pulsing,
    required this.borderRadius,
    required this.child,
  });

  @override
  State<_AlertPulse> createState() => _AlertPulseState();
}

class _AlertPulseState extends State<_AlertPulse>
    with SingleTickerProviderStateMixin {
  static const _color = Color(0xFFFFCC00); // systemYellow
  late final AnimationController _ctrl = AnimationController(
    vsync: this,
    duration: const Duration(milliseconds: 600),
  );

  @override
  void initState() {
    super.initState();
    if (widget.pulsing) _ctrl.repeat(reverse: true);
  }

  @override
  void didUpdateWidget(covariant _AlertPulse old) {
    super.didUpdateWidget(old);
    if (widget.pulsing && !_ctrl.isAnimating) {
      _ctrl.repeat(reverse: true);
    } else if (!widget.pulsing && _ctrl.isAnimating) {
      _ctrl.stop();
      _ctrl.value = 0;
    }
  }

  @override
  void dispose() {
    _ctrl.dispose();
    super.dispose();
  }

  @override
  Widget build(BuildContext context) {
    if (!widget.pulsing) return widget.child;
    final outerRadius = BorderRadius.circular(
      (widget.borderRadius.topLeft.x) + 2,
    );
    return Stack(
      clipBehavior: Clip.none,
      fit: StackFit.passthrough,
      children: [
        widget.child,
        Positioned(
          left: -2,
          top: -2,
          right: -2,
          bottom: -2,
          child: IgnorePointer(
            child: AnimatedBuilder(
              animation: _ctrl,
              builder: (context, _) {
                final t = _ctrl.value;
                return DecoratedBox(
                  decoration: BoxDecoration(
                    borderRadius: outerRadius,
                    border: Border.all(
                      color: _color.withValues(alpha: 0.6 + 0.4 * t),
                      width: 3,
                    ),
                    boxShadow: [
                      BoxShadow(
                        color: _color.withValues(alpha: 0.3 + 0.5 * t),
                        blurRadius: 12 + 12 * t,
                        spreadRadius: 1 + 2 * t,
                      ),
                    ],
                  ),
                );
              },
            ),
          ),
        ),
      ],
    );
  }
}
