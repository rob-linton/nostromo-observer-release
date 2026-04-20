import 'package:flutter/material.dart' show ReorderableListView;
import 'package:flutter/widgets.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';
import 'package:macos_ui/macos_ui.dart';

import '../state/session_order.dart';
import 'session_card.dart';

class SessionStack extends ConsumerWidget {
  const SessionStack({super.key});

  @override
  Widget build(BuildContext context, WidgetRef ref) {
    final sessions = ref.watch(orderedSessionsProvider);

    if (sessions.isEmpty) {
      final theme = MacosTheme.of(context);
      return Center(
        child: Padding(
          padding: const EdgeInsets.all(24),
          child: Column(
            mainAxisSize: MainAxisSize.min,
            crossAxisAlignment: CrossAxisAlignment.center,
            children: [
              Text(
                'No Claude Code sessions yet',
                style: theme.typography.title2,
              ),
              const SizedBox(height: 8),
              Text(
                'Start a `claude` CLI session on any project and it will appear here.',
                textAlign: TextAlign.center,
                style: theme.typography.body.copyWith(
                  color: theme.typography.body.color?.withValues(alpha: 0.7),
                ),
              ),
            ],
          ),
        ),
      );
    }

    // Snapshot of the id list exactly as we render — so `reorder()` receives
    // the same indices the user was looking at.
    final renderedIds = [for (final s in sessions) s.sessionId];

    return ReorderableListView.builder(
      padding: const EdgeInsets.all(12),
      itemCount: sessions.length,
      buildDefaultDragHandles: false,
      proxyDecorator: _proxyDecorator,
      onReorder: (oldIndex, newIndex) {
        ref
            .read(sessionOrderProvider.notifier)
            .reorder(renderedIds, oldIndex, newIndex);
      },
      itemBuilder: (context, i) {
        final s = sessions[i];
        return Padding(
          key: ValueKey(s.sessionId),
          padding: const EdgeInsets.only(bottom: 10),
          // ReorderableDelayedDragStartListener: press-and-hold to pick up a
          // card. Tap still passes through to the card's GestureDetector for
          // alert-ack, so quick taps don't initiate drags.
          child: ReorderableDelayedDragStartListener(
            index: i,
            child: SessionCard(session: s),
          ),
        );
      },
    );
  }

  static Widget _proxyDecorator(Widget child, int _, Animation<double> anim) {
    // Slight tilt + shadow while dragging; keeps native feel.
    return AnimatedBuilder(
      animation: anim,
      builder: (context, _) {
        final t = Curves.easeInOut.transform(anim.value);
        return Transform.scale(
          scale: 1.0 + 0.02 * t,
          child: Opacity(opacity: 1.0 - 0.05 * t, child: child),
        );
      },
      child: child,
    );
  }
}
