import 'package:flutter_test/flutter_test.dart';
import 'package:term/src/effort.dart';

// Spawn-effort resolution: every pane launches `claude --effort <level>` (no
// session-mode inject on top). `resolveSpawnEffort` maps the repo-root `.env`
// lever OBSERVER_TERM_EFFORT (plus the retired OBSERVER_TERM_ULTRACODE, for
// back-compat) to the level, or null = pass NO --effort flag.
void main() {
  // Run the resolver with a warning collector so each case can assert whether
  // a warning was (or was not) emitted.
  ({String? level, List<String> warnings}) resolve(Map<String, String> env) {
    final warnings = <String>[];
    final level = resolveSpawnEffort(env, warn: warnings.add);
    return (level: level, warnings: warnings);
  }

  group('resolveSpawnEffort — OBSERVER_TERM_EFFORT unset', () {
    test('defaults to xhigh with no warning', () {
      final r = resolve(const {});
      expect(r.level, 'xhigh');
      expect(r.level, kDefaultSpawnEffort);
      expect(r.warnings, isEmpty);
    });

    test('unrelated env vars do not change the default', () {
      final r = resolve(const {
        'PATH': '/usr/bin',
        'OBSERVER_TERM_HEADLESS': '0',
      });
      expect(r.level, 'xhigh');
      expect(r.warnings, isEmpty);
    });
  });

  group('resolveSpawnEffort — valid levels', () {
    for (final level in ['low', 'medium', 'high', 'xhigh', 'max']) {
      test('"$level" → $level', () {
        final r = resolve({'OBSERVER_TERM_EFFORT': level});
        expect(r.level, level);
        expect(r.warnings, isEmpty);
      });
    }

    test('the valid set is exactly the five --effort levels', () {
      expect(kValidSpawnEfforts, {'low', 'medium', 'high', 'xhigh', 'max'});
      expect(kValidSpawnEfforts, isNot(contains('ultracode')));
    });

    test(
      'case + surrounding whitespace are normalised (" XHIGH " → xhigh)',
      () {
        final r = resolve(const {'OBSERVER_TERM_EFFORT': ' XHIGH '});
        expect(r.level, 'xhigh');
        expect(r.warnings, isEmpty);
      },
    );

    test('mixed case with tabs/newlines ("\\tMax\\n" → max)', () {
      final r = resolve(const {'OBSERVER_TERM_EFFORT': '\tMax\n'});
      expect(r.level, 'max');
      expect(r.warnings, isEmpty);
    });
  });

  group('resolveSpawnEffort — disable values → null (no --effort flag)', () {
    for (final v in ['', '0', 'false', 'off', 'no', 'none', 'default']) {
      test('"$v" → null', () {
        final r = resolve({'OBSERVER_TERM_EFFORT': v});
        expect(r.level, isNull);
        expect(r.warnings, isEmpty);
      });
    }

    test('disable values are normalised too (" OFF ", "Default", "  ")', () {
      for (final v in [' OFF ', 'Default', 'NONE', '  ', 'False']) {
        final r = resolve({'OBSERVER_TERM_EFFORT': v});
        expect(r.level, isNull, reason: 'value "$v"');
        expect(r.warnings, isEmpty, reason: 'value "$v"');
      }
    });
  });

  group('resolveSpawnEffort — invalid values warn + fall back to xhigh', () {
    test(
      '"ultracode" is refused (operator: no ultracode) → xhigh + warning',
      () {
        final r = resolve(const {'OBSERVER_TERM_EFFORT': 'ultracode'});
        expect(r.level, 'xhigh');
        expect(r.warnings, hasLength(1));
        expect(r.warnings.single, contains('OBSERVER_TERM_EFFORT'));
        expect(r.warnings.single, contains('ultracode'));
        expect(r.warnings.single, contains('xhigh'));
        // One line — never a multi-line dump into stderr.
        expect(r.warnings.single, isNot(contains('\n')));
      },
    );

    test('"ULTRACODE" (any case) is rejected the same way', () {
      final r = resolve(const {'OBSERVER_TERM_EFFORT': ' ULTRACODE '});
      expect(r.level, 'xhigh');
      expect(r.warnings, hasLength(1));
    });

    test('garbage → xhigh + a warning quoting the raw value', () {
      final r = resolve(const {'OBSERVER_TERM_EFFORT': 'turbo-9000'});
      expect(r.level, 'xhigh');
      expect(r.warnings, hasLength(1));
      expect(r.warnings.single, contains('"turbo-9000"'));
    });

    test(
      'a truthy-looking value ("1", "yes") is NOT a level → xhigh + warning',
      () {
        for (final v in ['1', 'yes', 'true', 'on']) {
          final r = resolve({'OBSERVER_TERM_EFFORT': v});
          expect(r.level, 'xhigh', reason: 'value "$v"');
          expect(r.warnings, hasLength(1), reason: 'value "$v"');
        }
      },
    );

    test('the default warn sink (stderr) does not throw', () {
      expect(
        resolveSpawnEffort(const {'OBSERVER_TERM_EFFORT': 'bogus'}),
        'xhigh',
      );
    });
  });

  group('resolveSpawnEffort — legacy OBSERVER_TERM_ULTRACODE back-compat', () {
    for (final v in ['0', 'false', 'off', 'no', '', ' OFF ', 'False']) {
      test('OBSERVER_TERM_ULTRACODE="$v" (EFFORT unset) → null', () {
        final r = resolve({'OBSERVER_TERM_ULTRACODE': v});
        expect(r.level, isNull);
        expect(r.warnings, isEmpty);
      });
    }

    test('OBSERVER_TERM_ULTRACODE=1 (EFFORT unset) → xhigh', () {
      final r = resolve(const {'OBSERVER_TERM_ULTRACODE': '1'});
      expect(r.level, 'xhigh');
      expect(r.warnings, isEmpty);
    });

    test('any non-falsy legacy value ("true", "yes") → xhigh', () {
      for (final v in ['true', 'yes', 'on']) {
        final r = resolve({'OBSERVER_TERM_ULTRACODE': v});
        expect(r.level, 'xhigh', reason: 'value "$v"');
        expect(r.warnings, isEmpty, reason: 'value "$v"');
      }
    });
  });

  group('resolveSpawnEffort — OBSERVER_TERM_EFFORT beats the legacy lever', () {
    test('EFFORT=high wins over ULTRACODE=0', () {
      final r = resolve(const {
        'OBSERVER_TERM_EFFORT': 'high',
        'OBSERVER_TERM_ULTRACODE': '0',
      });
      expect(r.level, 'high');
      expect(r.warnings, isEmpty);
    });

    test('EFFORT=off wins over ULTRACODE=1', () {
      final r = resolve(const {
        'OBSERVER_TERM_EFFORT': 'off',
        'OBSERVER_TERM_ULTRACODE': '1',
      });
      expect(r.level, isNull);
    });

    test('an invalid EFFORT still falls back to xhigh (not to the legacy '
        'ULTRACODE=0 null) and warns', () {
      final r = resolve(const {
        'OBSERVER_TERM_EFFORT': 'bogus',
        'OBSERVER_TERM_ULTRACODE': '0',
      });
      expect(r.level, 'xhigh');
      expect(r.warnings, hasLength(1));
    });

    test('an EMPTY EFFORT is "set" (disable) and wins over ULTRACODE=1', () {
      final r = resolve(const {
        'OBSERVER_TERM_EFFORT': '',
        'OBSERVER_TERM_ULTRACODE': '1',
      });
      expect(r.level, isNull);
    });
  });

  group('spawn seed (the XO\'s effort handed to a broker-spawned worker)', () {
    test('a valid seed wins over OBSERVER_TERM_EFFORT', () {
      final r = resolve(const {
        'OBSERVER_TERM_SPAWN_EFFORT': 'medium',
        'OBSERVER_TERM_EFFORT': 'high',
      });
      expect(r.level, 'medium');
      expect(r.warnings, isEmpty);
    });
    test('every standard level is accepted as a seed', () {
      for (final l in ['low', 'medium', 'high', 'xhigh', 'max']) {
        expect(resolve({'OBSERVER_TERM_SPAWN_EFFORT': l}).level, l);
      }
      expect(resolve(const {'OBSERVER_TERM_SPAWN_EFFORT': ' MAX '}).level,
          'max');
    });
    test('an invalid seed is ignored (ultracode, garbage, empty, off)', () {
      for (final bad in ['ultracode', 'bogus', '', 'off']) {
        final r = resolve({
          'OBSERVER_TERM_SPAWN_EFFORT': bad,
          'OBSERVER_TERM_EFFORT': 'high',
        });
        expect(r.level, 'high', reason: 'seed "$bad" must fall through');
      }
      // …and with no OBSERVER_TERM_EFFORT, falls to the default.
      expect(resolve(const {'OBSERVER_TERM_SPAWN_EFFORT': 'ultracode'}).level,
          kDefaultSpawnEffort);
    });
  });

  group('effortFromResultText', () {
    test('reads both of claude\'s /effort replies (real 2.1.280 text)', () {
      expect(
          effortFromResultText('Current effort level: xhigh (Deeper reasoning '
              'than high, just below maximum (Fable 5, Opus 4.7+, Sonnet 5))'),
          'xhigh');
      expect(
          effortFromResultText('Set effort level to high (this session only): '
              'Comprehensive implementation'),
          'high');
      expect(
          effortFromResultText('Set effort level to ultracode (this session '
              'only): xhigh + dynamic workflow orchestration'),
          'ultracode');
    });
    test('anything else is null', () {
      expect(effortFromResultText('Set model to Opus 4.8'), isNull);
      expect(effortFromResultText('Set effort level to bogus'), isNull);
      expect(effortFromResultText('the effort level to high is fine'), isNull);
      expect(effortFromResultText(''), isNull);
    });
  });
}
