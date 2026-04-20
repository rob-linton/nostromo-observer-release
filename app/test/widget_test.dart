import 'package:flutter_riverpod/flutter_riverpod.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:session_observer/main.dart';

void main() {
  testWidgets('ObserverApp renders without throwing', (tester) async {
    await tester.pumpWidget(const ProviderScope(child: ObserverApp()));
    await tester.pump();
    expect(find.text('Claude Observer'), findsWidgets);
  });
}
