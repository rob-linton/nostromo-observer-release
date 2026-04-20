import 'package:flutter/cupertino.dart';
import 'package:flutter/material.dart' show Material;
import 'package:flutter_riverpod/flutter_riverpod.dart';
import 'package:macos_ui/macos_ui.dart';

import '../data/models/session.dart';
import '../state/grid_layout.dart';
import 'session_card.dart';

/// Spatial grid of session tiles. Each cwd is placed by the user into a
/// specific cell so the observer's layout mirrors the positions of the
/// terminals on the main screen. Unplaced cwds sit in a horizontally
/// scrollable tray strip below the grid. Drag a tile from tray to cell,
/// cell to cell, or cell back to tray. Drop onto an occupied cell swaps.
class SessionGrid extends ConsumerWidget {
  const SessionGrid({super.key});

  @override
  Widget build(BuildContext context, WidgetRef ref) {
    final layout = ref.watch(gridLayoutProvider);
    final placed = ref.watch(placedSessionsProvider);
    final trayed = ref.watch(trayedSessionsProvider);
    final byCwd = ref.watch(visibleSessionsByCwdProvider);
    final theme = MacosTheme.of(context);

    if (byCwd.isEmpty) {
      return _EmptyState(theme: theme);
    }

    return Column(
      children: [
        Expanded(
          child: Padding(
            padding: const EdgeInsets.all(12),
            child: _Grid(
              rows: layout.rows,
              cols: layout.cols,
              placed: placed,
              onDrop: (cwd, idx) =>
                  ref.read(gridLayoutProvider.notifier).place(cwd, idx),
            ),
          ),
        ),
        if (trayed.isNotEmpty)
          _Tray(
            sessions: trayed,
            onDropToTray: (cwd) =>
                ref.read(gridLayoutProvider.notifier).unplace(cwd),
          ),
      ],
    );
  }
}

class _EmptyState extends StatelessWidget {
  final MacosThemeData theme;
  const _EmptyState({required this.theme});

  @override
  Widget build(BuildContext context) {
    return Center(
      child: Padding(
        padding: const EdgeInsets.all(24),
        child: Column(
          mainAxisSize: MainAxisSize.min,
          children: [
            Text(
              'No visible sessions',
              style: theme.typography.title2,
            ),
            const SizedBox(height: 8),
            Text(
              'Start a `claude` CLI session on any project, or un-hide '
              'sessions from the toolbar.',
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
}

class _Grid extends StatelessWidget {
  final int rows;
  final int cols;
  final Map<int, Session> placed;
  final void Function(String cwd, int cellIndex) onDrop;

  const _Grid({
    required this.rows,
    required this.cols,
    required this.placed,
    required this.onDrop,
  });

  @override
  Widget build(BuildContext context) {
    final cells = <Widget>[
      for (var i = 0; i < rows * cols; i++)
        _Cell(
          index: i,
          session: placed[i],
          onAcceptCwd: (cwd) => onDrop(cwd, i),
        ),
    ];
    return LayoutBuilder(
      builder: (context, constraints) {
        const gap = 10.0;
        final cellWidth = (constraints.maxWidth - gap * (cols - 1)) / cols;
        final cellHeight = (constraints.maxHeight - gap * (rows - 1)) / rows;
        return Column(
          crossAxisAlignment: CrossAxisAlignment.stretch,
          children: [
            for (var r = 0; r < rows; r++) ...[
              if (r > 0) const SizedBox(height: gap),
              SizedBox(
                height: cellHeight,
                child: Row(
                  children: [
                    for (var c = 0; c < cols; c++) ...[
                      if (c > 0) const SizedBox(width: gap),
                      SizedBox(
                        width: cellWidth,
                        child: cells[r * cols + c],
                      ),
                    ],
                  ],
                ),
              ),
            ],
          ],
        );
      },
    );
  }
}

class _Cell extends StatelessWidget {
  final int index;
  final Session? session;
  final void Function(String cwd) onAcceptCwd;

  const _Cell({
    required this.index,
    required this.session,
    required this.onAcceptCwd,
  });

  @override
  Widget build(BuildContext context) {
    final theme = MacosTheme.of(context);
    return DragTarget<String>(
      onWillAcceptWithDetails: (_) => true,
      onAcceptWithDetails: (d) => onAcceptCwd(d.data),
      builder: (context, candidateData, rejectedData) {
        final hovering = candidateData.isNotEmpty;
        final content = session == null
            ? _EmptyCell(theme: theme, hovering: hovering)
            : LongPressDraggable<String>(
                data: session!.cwd,
                // Short delay — enough to distinguish from a click without
                // making drag feel laggy.
                delay: const Duration(milliseconds: 120),
                feedback: _DragFeedback(session: session!),
                childWhenDragging: Opacity(
                  opacity: 0.3,
                  child: SessionCard(session: session!),
                ),
                child: MouseRegion(
                  cursor: SystemMouseCursors.grab,
                  child: SessionCard(session: session!),
                ),
              );
        return AnimatedContainer(
          duration: const Duration(milliseconds: 120),
          decoration: BoxDecoration(
            borderRadius: BorderRadius.circular(10),
            border: hovering
                ? Border.all(color: theme.primaryColor, width: 2.0)
                : null,
          ),
          child: content,
        );
      },
    );
  }
}

class _EmptyCell extends ConsumerWidget {
  final MacosThemeData theme;
  final bool hovering;
  const _EmptyCell({required this.theme, required this.hovering});

  @override
  Widget build(BuildContext context, WidgetRef ref) {
    // If the tray has items, signal that empty cells are drop targets.
    final trayHasItems = ref.watch(trayedSessionsProvider).isNotEmpty;
    return Container(
      decoration: BoxDecoration(
        color: theme.canvasColor.withValues(alpha: 0.3),
        borderRadius: BorderRadius.circular(8),
        border: Border.all(
          color: theme.dividerColor.withValues(
            alpha: hovering ? 0.9 : (trayHasItems ? 0.7 : 0.4),
          ),
          width: 1,
        ),
      ),
      child: Center(
        child: Column(
          mainAxisSize: MainAxisSize.min,
          children: [
            MacosIcon(
              trayHasItems
                  ? CupertinoIcons.arrow_down_to_line
                  : CupertinoIcons.rectangle,
              size: 20,
              color: theme.typography.body.color?.withValues(
                alpha: trayHasItems ? 0.55 : 0.25,
              ),
            ),
            if (trayHasItems) ...[
              const SizedBox(height: 6),
              Text(
                'Drag here',
                style: theme.typography.caption1.copyWith(
                  color: theme.typography.caption1.color
                      ?.withValues(alpha: 0.55),
                ),
              ),
            ],
          ],
        ),
      ),
    );
  }
}

class _DragFeedback extends StatelessWidget {
  final Session session;
  const _DragFeedback({required this.session});

  @override
  Widget build(BuildContext context) {
    // Draggable feedback renders outside the widget tree so it loses the
    // ancestor `Material`/`Directionality` context that `Text` etc. need.
    // A bare `Material` wrap is enough.
    return Material(
      color: const Color(0x00000000),
      child: SizedBox(
        width: 260,
        height: 140,
        child: Opacity(
          opacity: 0.85,
          child: Transform.scale(
            scale: 1.04,
            child: SessionCard(session: session),
          ),
        ),
      ),
    );
  }
}

class _Tray extends ConsumerWidget {
  final List<Session> sessions;
  final void Function(String cwd) onDropToTray;
  const _Tray({required this.sessions, required this.onDropToTray});

  @override
  Widget build(BuildContext context, WidgetRef ref) {
    final theme = MacosTheme.of(context);
    return DragTarget<String>(
      onWillAcceptWithDetails: (_) => true,
      onAcceptWithDetails: (d) => onDropToTray(d.data),
      builder: (context, candidate, _) {
        final hovering = candidate.isNotEmpty;
        return Container(
          height: 96,
          decoration: BoxDecoration(
            color: theme.canvasColor.withValues(alpha: 0.5),
            border: Border(
              top: BorderSide(
                color: hovering
                    ? theme.primaryColor
                    : theme.dividerColor.withValues(alpha: 0.6),
                width: hovering ? 2 : 0.5,
              ),
            ),
          ),
          child: Padding(
            padding: const EdgeInsets.symmetric(horizontal: 12, vertical: 8),
            child: Row(
              children: [
                Padding(
                  padding: const EdgeInsets.only(right: 8),
                  child: Text(
                    'Unplaced',
                    style: theme.typography.caption1.copyWith(
                      color:
                          theme.typography.caption1.color?.withValues(alpha: 0.6),
                      fontWeight: FontWeight.w600,
                      letterSpacing: 0.5,
                    ),
                  ),
                ),
                Expanded(
                  child: SingleChildScrollView(
                    scrollDirection: Axis.horizontal,
                    child: Row(
                      children: [
                        for (final s in sessions)
                          Padding(
                            padding: const EdgeInsets.only(right: 8),
                            child: _TrayChip(session: s),
                          ),
                      ],
                    ),
                  ),
                ),
              ],
            ),
          ),
        );
      },
    );
  }
}

class _TrayChip extends StatelessWidget {
  final Session session;
  const _TrayChip({required this.session});

  @override
  Widget build(BuildContext context) {
    return LongPressDraggable<String>(
      data: session.cwd,
      delay: const Duration(milliseconds: 120),
      feedback: _DragFeedback(session: session),
      childWhenDragging: Opacity(
        opacity: 0.3,
        child: _ChipBody(session: session),
      ),
      child: MouseRegion(
        cursor: SystemMouseCursors.grab,
        child: _ChipBody(session: session),
      ),
    );
  }
}

class _ChipBody extends StatelessWidget {
  final Session session;
  const _ChipBody({required this.session});

  @override
  Widget build(BuildContext context) {
    final theme = MacosTheme.of(context);
    final dotColor = session.state.color;
    final name = _lastPathSegment(session.cwd);
    return Container(
      constraints: const BoxConstraints(minWidth: 140, maxWidth: 220),
      padding: const EdgeInsets.symmetric(horizontal: 10, vertical: 8),
      decoration: BoxDecoration(
        color: theme.canvasColor,
        borderRadius: BorderRadius.circular(8),
        // Same border rule as grid cards — one source of truth on the enum.
        border: Border.all(
          color: session.state.borderColor(theme.dividerColor),
          width: session.state.borderWidth,
        ),
      ),
      child: Row(
        mainAxisSize: MainAxisSize.min,
        children: [
          MacosIcon(
            CupertinoIcons.line_horizontal_3,
            size: 12,
            color: theme.typography.body.color?.withValues(alpha: 0.4),
          ),
          const SizedBox(width: 6),
          Container(
            width: 8,
            height: 8,
            decoration: BoxDecoration(color: dotColor, shape: BoxShape.circle),
          ),
          const SizedBox(width: 8),
          Flexible(
            child: Text(
              name,
              maxLines: 1,
              overflow: TextOverflow.ellipsis,
              style: theme.typography.body.copyWith(fontSize: 12),
            ),
          ),
        ],
      ),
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
