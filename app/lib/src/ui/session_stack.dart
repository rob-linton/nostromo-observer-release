import 'package:flutter/widgets.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';
import 'package:macos_ui/macos_ui.dart';

import '../state/providers.dart';
import 'session_card.dart';

class SessionStack extends ConsumerWidget {
  const SessionStack({super.key});

  @override
  Widget build(BuildContext context, WidgetRef ref) {
    final sessions = ref.watch(sortedSessionsProvider);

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

    return ListView.separated(
      padding: const EdgeInsets.all(12),
      itemCount: sessions.length,
      separatorBuilder: (_, _) => const SizedBox(height: 10),
      itemBuilder: (context, i) => SessionCard(session: sessions[i]),
    );
  }
}
