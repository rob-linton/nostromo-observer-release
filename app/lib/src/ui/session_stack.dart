import 'package:flutter/cupertino.dart';
import 'package:flutter/material.dart' show ReorderableListView;
import 'package:flutter_riverpod/flutter_riverpod.dart';
import 'package:macos_ui/macos_ui.dart';

import '../state/session_order.dart';
import 'session_card.dart';

class SessionStack extends ConsumerWidget {
  const SessionStack({super.key});

  @override
  Widget build(BuildContext context, WidgetRef ref) {
    final sessions = ref.watch(orderedSessionsProvider);
    final theme = MacosTheme.of(context);

    if (sessions.isEmpty) {
      return Center(
        child: Padding(
          padding: const EdgeInsets.all(24),
          child: Column(
            mainAxisSize: MainAxisSize.min,
            crossAxisAlignment: CrossAxisAlignment.center,
            children: [
              Text(
                'No visible sessions',
                style: theme.typography.title2,
              ),
              const SizedBox(height: 8),
              Text(
                'Start a `claude` CLI session on any project, or un-hide sessions from the toolbar.',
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
        // IntrinsicHeight makes `CrossAxisAlignment.stretch` usable inside
        // a ListView — without it both Row children have unbounded height
        // and the subtree silently fails to lay out.
        return Padding(
          key: ValueKey(s.sessionId),
          padding: const EdgeInsets.only(bottom: 10),
          child: IntrinsicHeight(
            child: Row(
              crossAxisAlignment: CrossAxisAlignment.stretch,
              children: [
                // Explicit drag handle: press-and-drag starts reorder
                // immediately. The rest of the card keeps its tap-to-expand
                // behaviour without fighting a long-press gate.
                ReorderableDragStartListener(
                  index: i,
                  child: MouseRegion(
                    cursor: SystemMouseCursors.grab,
                    child: Container(
                      width: 22,
                      alignment: Alignment.center,
                      decoration: BoxDecoration(
                        color: theme.dividerColor.withValues(alpha: 0.35),
                        borderRadius: const BorderRadius.only(
                          topLeft: Radius.circular(8),
                          bottomLeft: Radius.circular(8),
                        ),
                      ),
                      child: const MacosIcon(
                        CupertinoIcons.line_horizontal_3,
                        size: 14,
                      ),
                    ),
                  ),
                ),
                Expanded(child: SessionCard(session: s)),
              ],
            ),
          ),
        );
      },
    );
  }

  static Widget _proxyDecorator(Widget child, int _, Animation<double> anim) {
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
