import 'package:flutter_test/flutter_test.dart';
import 'package:term/main.dart' as desktop;

void main() {
  testWidgets('the default launch leaves live connections disabled', (
    tester,
  ) async {
    // Never start a real desktop client, even when passed the live build flag.
    expect(const bool.fromEnvironment('NOSTROMO_LIVE_OPT_IN'), isFalse);
    desktop.main();
    await tester.pumpAndSettle();
    expect(find.textContaining('Live connections disabled'), findsOneWidget);
  });
}
