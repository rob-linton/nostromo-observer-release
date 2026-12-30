import 'package:flutter_test/flutter_test.dart';
import 'package:term/src/headless_worker.dart';

// Model-inheritance core (Phase C, operator directive 2026-09-03): a worker
// inherits the controller's model, and the model — unlike the effort, which is
// fixed at the launch `--effort` level — may change live. `resolveModelArg` maps
// a controller status-line model DISPLAY to a `/model`/`--model` arg; a null
// means "unknown → use the account default", which is always safe.
void main() {
  group('resolveModelArg', () {
    test('passes a real claude-<family>- id through verbatim', () {
      expect(resolveModelArg('claude-opus-4-8'), 'claude-opus-4-8');
      expect(resolveModelArg('claude-haiku-4-5-20251001'),
          'claude-haiku-4-5-20251001');
    });

    test('rejects a claude-* token that is NOT a model id (→ null)', () {
      // A git branch or cwd basename beginning with "claude-" must not be
      // mistaken for a model id (mirrors the broker's model_display).
      expect(resolveModelArg('claude-fix-status-line'), isNull);
      expect(resolveModelArg('claude-demo-project'), isNull);
    });

    test('accepts a bare family alias (lowercased)', () {
      expect(resolveModelArg('opus'), 'opus');
      expect(resolveModelArg('Sonnet'), 'sonnet');
      expect(resolveModelArg('HAIKU'), 'haiku');
      expect(resolveModelArg('default'), 'default');
    });

    test('maps a KNOWN "<Family> <version>" to its verified exact id', () {
      expect(resolveModelArg('Opus 4.8'), 'claude-opus-4-8');
      expect(resolveModelArg('Sonnet 5'), 'claude-sonnet-5');
      expect(resolveModelArg('Fable 5'), 'claude-fable-5');
      // Haiku's real id carries a date suffix — must be the exact allowlisted id,
      // NOT a mechanically-dashed "claude-haiku-4-5".
      expect(resolveModelArg('Haiku 4.5'), 'claude-haiku-4-5-20251001');
    });

    test('falls back to the family ALIAS for an unknown version (never a guess)', () {
      // An unlisted <Family> <version> resolves to the always-valid family alias
      // (right family, current version) rather than a fabricated id that /model
      // would reject.
      expect(resolveModelArg('Opus 9.9'), 'opus');
      expect(resolveModelArg('Sonnet 42'), 'sonnet');
    });

    test('tolerates surrounding whitespace', () {
      expect(resolveModelArg('  Opus 4.8  '), 'claude-opus-4-8');
    });

    test('returns null for empty or unrecognizable input (→ account default)', () {
      expect(resolveModelArg(''), isNull);
      expect(resolveModelArg('   '), isNull);
      expect(resolveModelArg('Some Marketing Name'), isNull);
      expect(resolveModelArg('GPT 4'), isNull); // non-Claude family
    });
  });
}
