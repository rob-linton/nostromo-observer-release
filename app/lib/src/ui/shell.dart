import 'package:flutter/cupertino.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';
import 'package:macos_ui/macos_ui.dart';

import '../data/ws_client.dart';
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
    }
  }

  @override
  Widget build(BuildContext context) {
    return MacosScaffold(
      toolBar: _toolBar(context),
      children: [
        ContentArea(
          builder: (context, _) => const SessionStack(),
        ),
      ],
    );
  }

  ToolBar _toolBar(BuildContext context) {
    final conn = ref.watch(connectionStatusProvider);
    final connected = conn.whenOrNull(data: (s) => s == WsConnectionStatus.connected) ?? false;
    final muted = ref.watch(muteControllerProvider);

    return ToolBar(
      leading: Padding(
        padding: const EdgeInsets.only(left: 12, right: 8),
        child: _connectionDot(connected),
      ),
      title: const Text('Claude Observer'),
      titleWidth: 200,
      actions: [
        ToolBarIconButton(
          label: muted ? 'Unmute' : 'Mute bell',
          icon: MacosIcon(
            muted ? CupertinoIcons.speaker_slash : CupertinoIcons.bell,
          ),
          showLabel: true,
          onPressed: () => ref.read(muteControllerProvider.notifier).toggle(),
        ),
        ToolBarIconButton(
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
