import 'package:flutter_riverpod/flutter_riverpod.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:flutter/widgets.dart';
import 'package:macos_ui/macos_ui.dart';
import 'package:shared_preferences/shared_preferences.dart';
import 'package:session_observer/src/state/grid_layout.dart';
import 'package:session_observer/src/ui/session_stack.dart';
import 'package:session_observer/src/state/providers.dart';

void main() {
  test('default preview never creates an API client, including on wake', () {
    final container = ProviderContainer(overrides: [
      apiClientProvider.overrideWith((_) => throw StateError('unexpected API')),
    ]);
    addTearDown(container.dispose);
    expect(offlinePreview, isTrue);
    expect(container.read(sessionsProvider).values.map((s) => s.cwd),
        everyElement(startsWith('/demo/')));
    expect(container.read(sessionsProvider), hasLength(3));
    final socket = container.read(wsClientProvider);
    socket.forceReconnect();
    expect(socket.url, isNull);
    expect(socket.api, isNull);
  });

  testWidgets('offline sample projects appear in the grid', (tester) async {
    SharedPreferences.setMockInitialValues({});
    await tester.binding.setSurfaceSize(const Size(1200, 800));
    addTearDown(() => tester.binding.setSurfaceSize(null));
    await tester.pumpWidget(
      ProviderScope(
        child: MacosApp(
          home: Consumer(builder: (context, ref, _) {
            ref.watch(gridAutoPlaceObserverProvider);
            return const SessionGrid();
          }),
        ),
      ),
    );
    await tester.pump();
    await tester.pump(const Duration(milliseconds: 400));
    expect(find.text('Test recurring events'), findsOneWidget);
    expect(find.text('Review text size controls'), findsOneWidget);
    expect(find.text('Check the export format'), findsOneWidget);
    await tester.pumpWidget(const SizedBox());
    await tester.pump(const Duration(seconds: 1));
  });
}
