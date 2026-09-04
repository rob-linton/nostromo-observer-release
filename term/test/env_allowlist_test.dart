import 'package:flutter_test/flutter_test.dart';
import 'package:term/src/env.dart';

// Billing-safety invariant (Phase C): a worker/controller env must NEVER carry
// ANTHROPIC_API_KEY / ANTHROPIC_AUTH_TOKEN (→ pay-per-token API billing) or a
// static CLAUDE_CODE_OAUTH_TOKEN (→ defeats account-failover). Every pane must
// authenticate from ~/.nostromo-review-agent/.credentials.json (the Max subscription).
void main() {
  Map<String, String> build(Map<String, String> env) => buildEnvAllowlist(
        paneId: 'p',
        isController: false,
        env: env,
      );

  test('strips ANTHROPIC_API_KEY even though it matches the ANTHROPIC_ prefix', () {
    final out = build({
      'ANTHROPIC_API_KEY': 'synthetic-inert-value',
      'ANTHROPIC_MODEL': 'claude-opus-4-8', // a benign ANTHROPIC_ var still passes
    });
    expect(out.containsKey('ANTHROPIC_API_KEY'), isFalse,
        reason: 'API key must be stripped — it would flip the pane to API billing');
    expect(out['ANTHROPIC_MODEL'], 'claude-opus-4-8');
  });

  test('strips ANTHROPIC_AUTH_TOKEN and CLAUDE_CODE_OAUTH_TOKEN', () {
    final out = build({
      'ANTHROPIC_AUTH_TOKEN': 'nope',
      'CLAUDE_CODE_OAUTH_TOKEN': 'static-token-would-defeat-failover',
      'CLAUDE_CONFIG_DIR': '/some/dir', // ordinary configuration is isolated
    });
    expect(out.containsKey('ANTHROPIC_AUTH_TOKEN'), isFalse);
    expect(out.containsKey('CLAUDE_CODE_OAUTH_TOKEN'), isFalse,
        reason: 'a static OAuth token pins auth + defeats account-failover');
    expect(out['CLAUDE_CONFIG_DIR'], '/tmp/.nostromo-review-agent');
  });

  test('passes through the prefixes it needs and the synthetic pane id', () {
    final out = build({'GIT_AUTHOR_NAME': 'x', 'IRRELEVANT': 'y'});
    expect(out['GIT_AUTHOR_NAME'], 'x');
    expect(out.containsKey('IRRELEVANT'), isFalse);
    expect(out['OBSERVER_TERM_PANE_ID'], 'p');
  });
}
