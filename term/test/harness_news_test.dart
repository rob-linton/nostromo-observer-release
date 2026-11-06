import 'package:flutter_test/flutter_test.dart';
import 'package:term/src/harness_news.dart';

void main() {
  group('harnessNewsEnabled', () {
    test('unset → on', () => expect(harnessNewsEnabled({}), isTrue));
    test('falsy values → off', () {
      for (final v in ['0', 'false', 'OFF', ' no ', '']) {
        expect(harnessNewsEnabled({'OBSERVER_TERM_HARNESS_NEWS': v}), isFalse,
            reason: 'value "$v"');
      }
    });
    test('anything else → on', () {
      for (final v in ['1', 'yes', 'on']) {
        expect(harnessNewsEnabled({'OBSERVER_TERM_HARNESS_NEWS': v}), isTrue);
      }
    });
  });

  group('parsePendingCount', () {
    test('a count is read', () {
      expect(parsePendingCount('2\n'), 2);
      expect(parsePendingCount(' 0 '), 0);
    });
    test('garbage, empty or negative → 0 (never an inject)', () {
      for (final s in ['', 'harness news: nothing pending', '-1', 'Traceback']) {
        expect(parsePendingCount(s), 0, reason: 'stdout "$s"');
      }
    });
  });

  test('the injected command is /harness-news', () {
    expect(kHarnessNewsCommand, '/harness-news');
  });
}
