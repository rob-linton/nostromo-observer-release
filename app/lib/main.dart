import 'package:flutter/cupertino.dart';
import 'package:flutter/material.dart' show ThemeMode;
import 'package:flutter_riverpod/flutter_riverpod.dart';
import 'package:macos_ui/macos_ui.dart';
import 'package:window_manager/window_manager.dart';

Future<void> main() async {
  if (!const bool.fromEnvironment('NOSTROMO_LIVE_OPT_IN')) {
    runApp(const Directionality(
      textDirection: TextDirection.ltr,
      child: Center(child: Text('NOSTROMO review • Live connections disabled. See the README for the offline demo.')),
    ));
    return;
  }
  WidgetsFlutterBinding.ensureInitialized();
  await windowManager.ensureInitialized();

  const options = WindowOptions(
    size: Size(560, 900),
    minimumSize: Size(420, 600),
    center: false,
    title: 'Claude Observer',
    titleBarStyle: TitleBarStyle.normal,
  );
  await windowManager.waitUntilReadyToShow(options, () async {
    await windowManager.show();
    await windowManager.focus();
  });

  runApp(const ProviderScope(child: ObserverApp()));
}

class ObserverApp extends StatelessWidget {
  const ObserverApp({super.key});

  @override
  Widget build(BuildContext context) {
    return MacosApp(
      title: 'Claude Observer',
      theme: MacosThemeData.light(),
      darkTheme: MacosThemeData.dark(),
      themeMode: ThemeMode.system,
      debugShowCheckedModeBanner: false,
      home: const _EmptyShell(),
    );
  }
}

class _EmptyShell extends StatelessWidget {
  const _EmptyShell();

  @override
  Widget build(BuildContext context) {
    return MacosWindow(
      child: MacosScaffold(
        toolBar: ToolBar(
          title: const Text('Claude Observer'),
          titleWidth: 200,
        ),
        children: [
          ContentArea(
            builder: (context, _) => const Center(
              child: Text(
                'Phase 0 — scaffold ready. Daemon + data coming next.',
              ),
            ),
          ),
        ],
      ),
    );
  }
}
