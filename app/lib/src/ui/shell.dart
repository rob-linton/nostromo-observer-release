import 'package:flutter/cupertino.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';
import 'package:macos_ui/macos_ui.dart';

import '../data/ws_client.dart';
import '../state/grid_layout.dart';
import '../state/hidden_sessions.dart';
import '../state/providers.dart';
import 'alert_service.dart';
import 'session_stack.dart';

class ObserverShell extends ConsumerStatefulWidget {
  const ObserverShell({super.key});

  @override
  ConsumerState<ObserverShell> createState() => _ObserverShellState();
}

class _ObserverShellState extends ConsumerState<ObserverShell>
    with WidgetsBindingObserver {
  @override
  void initState() {
    super.initState();
    WidgetsBinding.instance.addObserver(this);
    // Eagerly construct the alert service so it subscribes to WS from start.
    ref.read(alertServiceProvider);
    // And the sessions notifier + WS client.
    ref.read(sessionsProvider);
    // Subscribe sticky-alert tracking to WS from startup too, otherwise the
    // provider would only wire up the first time a card reads it.
    ref.read(stickyAlertCwdsProvider);
  }

  @override
  void dispose() {
    WidgetsBinding.instance.removeObserver(this);
    super.dispose();
  }

  @override
  void didChangeAppLifecycleState(AppLifecycleState state) {
    if (state == AppLifecycleState.resumed) {
      // System wake / app foregrounded — force-reconnect WS so we don't sit on
      // a zombie socket.
      ref.read(wsClientProvider).forceReconnect();
      // Focus returning to the app counts as "I've seen it"; drop any
      // lingering attention markers. Redundant with the pointer listener
      // below for click-to-focus, but covers keyboard/Mission-Control focus.
      ref.read(stickyAlertCwdsProvider.notifier).clearAll();
    }
  }

  @override
  Widget build(BuildContext context) {
    // Mount the auto-place side-effect so brand-new cwds drop into the
    // first empty cell automatically.
    ref.watch(gridAutoPlaceObserverProvider);
    // Any pointer landing inside the app window counts as the user noticing
    // attention markers; clear them. Translucent so children still receive
    // the event normally.
    return Listener(
      behavior: HitTestBehavior.translucent,
      onPointerDown: (_) =>
          ref.read(stickyAlertCwdsProvider.notifier).clearAll(),
      child: MacosScaffold(
        toolBar: _toolBar(context),
        children: [
          ContentArea(
            builder: (context, _) => const SessionGrid(),
          ),
        ],
      ),
    );
  }

  ToolBar _toolBar(BuildContext context) {
    final conn = ref.watch(connectionStatusProvider);
    final connected =
        conn.whenOrNull(data: (s) => s == WsConnectionStatus.connected) ??
            false;
    final muted = ref.watch(muteControllerProvider);
    final hiddenCount = ref.watch(hiddenSessionsProvider).length;

    return ToolBar(
      leading: Padding(
        padding: const EdgeInsets.only(left: 12, right: 8),
        child: offlinePreview
            ? const Text('Offline preview')
            : _connectionDot(connected),
      ),
      title: const Text('Claude Observer'),
      titleWidth: 180,
      actions: [
        CustomToolbarItem(inToolbarBuilder: (_) => const _GridShapePicker()),
        if (hiddenCount > 0)
          ToolBarIconButton(
            label: 'Show $hiddenCount hidden',
            icon: const MacosIcon(CupertinoIcons.eye),
            showLabel: true,
            onPressed: () =>
                ref.read(hiddenSessionsProvider.notifier).clear(),
          ),
        ToolBarIconButton(
          label: muted ? 'Unmute' : 'Mute bell',
          icon: MacosIcon(
            muted ? CupertinoIcons.speaker_slash : CupertinoIcons.bell,
          ),
          showLabel: true,
          onPressed: () => ref.read(muteControllerProvider.notifier).toggle(),
        ),
        if (!offlinePreview) ToolBarIconButton(
          label: 'Reconnect',
          icon: const MacosIcon(CupertinoIcons.arrow_clockwise),
          showLabel: true,
          onPressed: () => ref.read(wsClientProvider).forceReconnect(),
        ),
      ],
    );
  }

  Widget _connectionDot(bool connected) {
    return Row(
      mainAxisSize: MainAxisSize.min,
      children: [
        Container(
          width: 8,
          height: 8,
          decoration: BoxDecoration(
            shape: BoxShape.circle,
            color: connected
                ? const Color(0xFF34C759)
                : const Color(0xFFFF3B30),
          ),
        ),
        const SizedBox(width: 6),
        Text(connected ? 'Connected' : 'Daemon offline — retrying…'),
      ],
    );
  }
}

class _GridShapePicker extends ConsumerWidget {
  const _GridShapePicker();

  // rows × cols. Keep 1×1 first for the single-session case, then common
  // tiling-manager presets.
  static const _shapes = <(int rows, int cols)>[
    (1, 1),
    (2, 1),
    (1, 2),
    (2, 2),
    (3, 2),
    (2, 3),
    (3, 3),
    (4, 3),
  ];

  @override
  Widget build(BuildContext context, WidgetRef ref) {
    final layout = ref.watch(gridLayoutProvider);
    final current = (layout.rows, layout.cols);
    return Padding(
      padding: const EdgeInsets.symmetric(horizontal: 4),
      child: MacosPopupButton<(int, int)>(
        value: _shapes.contains(current) ? current : null,
        hint: Text('${layout.rows}×${layout.cols}'),
        items: [
          for (final s in _shapes)
            MacosPopupMenuItem<(int, int)>(
              value: s,
              child: Text('${s.$1}×${s.$2}'),
            ),
        ],
        onChanged: (v) {
          if (v == null) return;
          ref.read(gridLayoutProvider.notifier).resize(v.$1, v.$2);
        },
      ),
    );
  }
}
