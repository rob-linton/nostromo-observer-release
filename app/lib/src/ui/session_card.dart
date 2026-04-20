import 'dart:async';

import 'package:flutter/cupertino.dart';
import 'package:flutter_animate/flutter_animate.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';
import 'package:macos_ui/macos_ui.dart';

import '../data/models/session.dart';
import '../data/models/session_state.dart';
import '../state/hidden_sessions.dart';
import '../state/providers.dart';
import 'common/prompt_line.dart';
import 'common/relative_time.dart';
import 'common/state_indicator.dart';

/// A session card. Two layouts:
///   * compact: shown in the stack, limited to 3 prompts, tap to expand.
///   * expanded: one card filling the content area, shows all prompts + close.
class SessionCard extends ConsumerWidget {
  final Session session;
  final bool expanded;
  const SessionCard({super.key, required this.session, this.expanded = false});

  static const int _compactPromptLimit = 3;

  /// Animation rule: only `waiting_input` (orange) and `error` (red) pulse.
  /// Green = "I'm busy, please ignore me" → no pulse.
  /// Gray = nothing to show → no pulse.
  static bool _pulseFor(SessionState s) =>
      s == SessionState.waitingInput || s == SessionState.error;

  @override
  Widget build(BuildContext context, WidgetRef ref) {
    final alerting =
        ref.watch(alertingSessionsProvider.select((a) => a.isAlerting(session.sessionId)));
    final theme = MacosTheme.of(context);
    final pulseColor = session.state.color;
    final shouldPulse = _pulseFor(session.state);

    // Border: highlighted for anything that wants attention (pulsing states OR
    // any alerting state), flat for neutral/green sessions.
    final highlighted = shouldPulse || alerting;

    final card = Container(
      decoration: BoxDecoration(
        color: theme.canvasColor,
        borderRadius: BorderRadius.circular(8),
        border: Border.all(
          color: highlighted
              ? pulseColor.withValues(alpha: 0.9)
              : theme.dividerColor,
          width: highlighted ? 2.0 : 0.5,
        ),
      ),
      padding: const EdgeInsets.all(12),
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.start,
        mainAxisSize: MainAxisSize.min,
        children: [
          _header(context, ref, theme),
          const SizedBox(height: 8),
          _toolRow(theme),
          const SizedBox(height: 8),
          _promptsBlock(theme),
        ],
      ),
    );

    final animated = shouldPulse
        ? card
            .animate(onPlay: (c) => c.repeat())
            .shimmer(
              duration: 1400.ms,
              color: pulseColor.withValues(alpha: 0.35),
            )
            .scaleXY(
              begin: 1.0,
              end: 1.01,
              duration: 700.ms,
              curve: Curves.easeInOut,
            )
            .then()
            .scaleXY(
              begin: 1.01,
              end: 1.0,
              duration: 700.ms,
              curve: Curves.easeInOut,
            )
        : card;

    if (expanded) return animated;

    // Collapsed: whole card is a tap target.
    //   single click → expand + ack alerts
    //   double click → raise the claude window behind this session
    //
    // Flutter delays `onTap` by ~300 ms when `onDoubleTap` is also set; that's
    // standard behaviour and matches macOS double-click semantics.
    return GestureDetector(
      behavior: HitTestBehavior.opaque,
      onTap: () {
        if (alerting) {
          ref
              .read(alertingSessionsProvider.notifier)
              .acknowledgeSession(session.sessionId);
        }
        ref.read(expandedSessionIdProvider.notifier).state = session.sessionId;
      },
      onDoubleTap: () {
        _surface(ref);
      },
      child: animated,
    );
  }

  void _surface(WidgetRef ref) {
    unawaited(ref.read(apiClientProvider).surfaceSession(session.sessionId));
  }

  Widget _header(BuildContext context, WidgetRef ref, MacosThemeData theme) {
    return Row(
      crossAxisAlignment: CrossAxisAlignment.center,
      children: [
        StateIndicator(state: session.state),
        const SizedBox(width: 8),
        Expanded(
          child: Text(
            session.displayName,
            maxLines: 1,
            overflow: TextOverflow.ellipsis,
            style: theme.typography.headline.copyWith(fontSize: 14),
          ),
        ),
        const SizedBox(width: 8),
        Text(
          session.state.label,
          style: theme.typography.caption1.copyWith(
            color: session.state.color,
            fontWeight: FontWeight.w600,
          ),
        ),
        const SizedBox(width: 8),
        RelativeTime(epochSecs: session.lastEventAt),
        if (expanded) ...[
          const SizedBox(width: 10),
          _HeaderIconButton(
            icon: CupertinoIcons.arrow_up_right_square,
            tooltip: 'Raise the claude window',
            onTap: () => _surface(ref),
          ),
          const SizedBox(width: 6),
          _HeaderIconButton(
            icon: CupertinoIcons.eye_slash,
            tooltip: 'Hide until next activity',
            onTap: () {
              ref.read(hiddenSessionsProvider.notifier).hide(session.sessionId);
              ref.read(expandedSessionIdProvider.notifier).state = null;
            },
          ),
          const SizedBox(width: 6),
          _HeaderIconButton(
            icon: CupertinoIcons.xmark,
            tooltip: 'Close',
            onTap: () =>
                ref.read(expandedSessionIdProvider.notifier).state = null,
          ),
        ],
      ],
    );
  }

  Widget _toolRow(MacosThemeData theme) {
    final tool = session.currentTool ?? '(none)';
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
              fontSize: 12,
              fontFamily: 'Menlo',
            ),
          ),
        ),
      ],
    );
  }

  Widget _promptsBlock(MacosThemeData theme) {
    final prompts = session.lastPrompts;
    if (prompts.isEmpty) {
      return Text(
        'No prompts yet',
        style: theme.typography.caption1.copyWith(
          color: theme.typography.caption1.color?.withValues(alpha: 0.5),
          fontStyle: FontStyle.italic,
        ),
      );
    }
    final shown = expanded ? prompts : prompts.take(_compactPromptLimit).toList();
    final hidden = prompts.length - shown.length;
    return Column(
      crossAxisAlignment: CrossAxisAlignment.start,
      children: [
        Text(
          expanded
              ? 'Prompts (${prompts.length})'
              : 'Last ${shown.length} prompt${shown.length == 1 ? '' : 's'}',
          style: theme.typography.caption1.copyWith(
            color: theme.typography.caption1.color?.withValues(alpha: 0.6),
            fontWeight: FontWeight.w600,
            letterSpacing: 0.5,
          ),
        ),
        const SizedBox(height: 4),
        ...shown.map((p) => PromptLine(text: p.prompt, expanded: expanded)),
        if (!expanded && hidden > 0)
          Padding(
            padding: const EdgeInsets.only(top: 4),
            child: Text(
              '+ $hidden more — click to expand',
              style: theme.typography.caption1.copyWith(
                color: theme.typography.caption1.color?.withValues(alpha: 0.55),
                fontStyle: FontStyle.italic,
              ),
            ),
          ),
      ],
    );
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
            width: 22,
            height: 22,
            alignment: Alignment.center,
            decoration: BoxDecoration(
              color: MacosColors.systemGrayColor.withValues(alpha: 0.15),
              shape: BoxShape.circle,
            ),
            child: MacosIcon(icon, size: 12),
          ),
        ),
      ),
    );
  }
}
