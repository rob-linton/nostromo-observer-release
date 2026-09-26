import 'package:flutter_test/flutter_test.dart';
import 'package:term/src/fatal_context.dart';

void main() {
  test('the real context overflow fires', () {
    expect(isFatalContextError('API Error: 400 prompt is too long: 1012345 tokens > 1000000 maximum'), isTrue);
  });
  test('prose merely mentioning the phrase does not fire', () {
    expect(isFatalContextError('the doc says a prompt is too long when it overflows'), isFalse);
  });
  test('the 09-24 outage line (a revoked login) does not fire (panele159:K2)', () {
    const line = 'Prompt is too long · automatic compaction failed: Please run /login · '
        'API Error: 401 OAuth access token has been revoked';
    expect(isFatalContextError(line), isFalse);
    expect(isAuthFailure(line), isTrue);
  });
  test('an expired-token 401 beside an overflow does not fire', () {
    expect(isFatalContextError('prompt is too long … API Error: 401 authentication_error'), isFalse);
  });
}
