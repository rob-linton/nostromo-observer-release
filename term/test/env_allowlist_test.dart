import 'package:flutter_test/flutter_test.dart';
import 'package:term/src/env.dart';

void main() {
  test('only explicitly allowed values reach an agent', () {
    final env = buildEnvAllowlist(
      paneId: 'demo',
      env: const {
        'PATH': '/usr/bin',
        'OPENAI_API_KEY': 'example',
        'ANTHROPIC_AUTH_TOKEN': 'example',
        'CLAUDE_CODE_OAUTH_TOKEN': 'example',
        'CLAUDE_CONFIG_DIR': '/example/untrusted',
        'GIT_ASKPASS': '/example/helper',
        'OBSERVER_TERM_TOKEN': 'example',
        'AWS_PROFILE': 'example',
      },
    );
    expect(env['PATH'], '/usr/bin');
    expect(env['OBSERVER_TERM_PANE_ID'], 'demo');
    expect(env['CLAUDE_CONFIG_DIR'], endsWith('/.observer-term-review/agent-config'));
    expect(env.values, isNot(contains('example')));
    expect(env.containsKey('GIT_ASKPASS'), isFalse);
  });
}
