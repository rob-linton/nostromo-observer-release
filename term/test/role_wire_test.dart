// S0.5 (Dart half) — the wire-freeze tripwire for the XO/Crew rename (§9.3).
//
// The display strings became XO / CREW, but every hop between the term, the
// broker and the bridge keys on the byte strings `controller` / `worker`. This
// test pins the register body — the one place the term writes a role onto the
// wire — so a future display-rename cannot silently change what is serialised.
// Its Rust counterpart (`serde_json::to_string(&Role::Controller) ==
// "\"controller\""`) is w1's; together they are the S0.5 pin pair.
import 'dart:io';

import 'package:flutter_test/flutter_test.dart';
import 'package:term/src/broker_client.dart';

void main() {
  group('S0.5 · wire role freeze', () {
    test('roleWire emits the frozen byte strings, both variants', () {
      // Non-vacuity: both enum variants are exercised (§9.3 has exactly two).
      expect(Role.values, hasLength(2));
      expect(roleWire(Role.controller), 'controller');
      expect(roleWire(Role.worker), 'worker');
    });

    test('the /panes/register body serialises role to the frozen wire value',
        () {
      final controllerBody = registerBody(
        label: 'ctl',
        cwd: '/tmp/x',
        cols: 80,
        rows: 24,
        role: Role.controller,
        headless: false,
      );
      final workerBody = registerBody(
        label: 'wrk',
        cwd: '/tmp/y',
        cols: 120,
        rows: 40,
        role: Role.worker,
        headless: true,
      );
      expect(controllerBody['role'], 'controller',
          reason: 'register body must post controller, not the XO display word');
      expect(workerBody['role'], 'worker',
          reason: 'register body must post worker, not the CREW display word');
      // The rest of the body is carried through unchanged.
      expect(controllerBody['headless'], false);
      expect(workerBody['headless'], true);
    });

    test('roleDisplay is display-only and is never a wire value', () {
      expect(roleDisplay(Role.controller), 'XO');
      expect(roleDisplay(Role.worker), 'CREW');
      // A rename bug that pointed the wire at the display word would make these
      // collide; keep them provably distinct.
      expect(roleDisplay(Role.controller),
          isNot(equals(roleWire(Role.controller))));
      expect(roleDisplay(Role.worker), isNot(equals(roleWire(Role.worker))));
    });

    test('roleFromWire round-trips, and a DISPLAY word is never a controller',
        () {
      // The read side of every wire surface: OBSERVER_REVIEW_SPAWN_ROLE, the
      // roster/spawn frames, the dock-icon arg.
      for (final r in Role.values) {
        expect(roleFromWire(roleWire(r)), r,
            reason: 'roleFromWire must invert roleWire for $r');
      }
      // Only the exact frozen byte string is a controller. The Flag Bridge
      // display words must NEVER be read back as one — that is the leak this
      // pin exists to catch.
      const notControllers = [
        'XO',
        'xo',
        'CREW',
        'crew',
        'Controller',
        'CONTROLLER',
        'controllers',
        '',
        null,
      ];
      for (final s in notControllers) {
        expect(roleFromWire(s), Role.worker,
            reason: '${s ?? "null"} must not parse as the controller role');
      }
      expect(notControllers, hasLength(9), reason: 'non-vacuity');
    });

    // Second half of the tripwire: `roleWire`/`roleFromWire` must remain the ONLY
    // place the term turns a role into a wire string or back. A rename that
    // hand-rolls a fresh `role == 'controller' ? …` somewhere else would slip past
    // the value assertions above entirely — which is exactly how the spawn env
    // (OBSERVER_REVIEW_SPAWN_ROLE), the dock-icon arg and the roster comparisons were
    // left unpinned before DoD-1.
    test('no hand-rolled role literals outside the canonical mappers', () {
      // `flutter test` runs with CWD = the package root, so `lib/` resolves.
      final lib = Directory('lib');
      expect(lib.existsSync(), isTrue, reason: 'lib/ must be readable');
      final literal = RegExp("""['"](controller|worker)['"]""");
      var scanned = 0;
      final offenders = <String>[];
      for (final f in lib.listSync(recursive: true).whereType<File>()) {
        if (!f.path.endsWith('.dart')) continue;
        scanned++;
        // The canonical mappers legitimately hold the literals.
        if (f.path.endsWith('broker_client.dart')) continue;
        final lines = f.readAsLinesSync();
        for (var i = 0; i < lines.length; i++) {
          final t = lines[i].trimLeft();
          if (t.startsWith('//')) continue; // prose, not code
          if (literal.hasMatch(t)) offenders.add('${f.path}:${i + 1}: $t');
        }
      }
      expect(scanned, greaterThanOrEqualTo(20),
          reason: 'non-vacuity: the scan must actually see lib/ ($scanned files)');
      // …and the canonical file really is where the literals live.
      final canonical = File('lib/src/broker_client.dart').readAsStringSync();
      expect(canonical, contains("'controller'"));
      expect(canonical, contains("'worker'"));
      expect(offenders, isEmpty,
          reason: 'route these through roleWire()/roleFromWire() so the DoD-1 '
              'wire freeze keeps covering them:\n${offenders.join("\n")}');
    });

    // The literal scan above catches a bare `'controller'` creeping back, but not a
    // DISPLAY word substituted into a wire position (`setDockIcon('XO')`). These two
    // named surfaces — the dock-icon arg and OBSERVER_REVIEW_SPAWN_ROLE — are therefore
    // pinned to the mapper itself: whatever the argument is, it must come from
    // roleWire()/roleFromWire().
    test('the dock-icon arg and the spawn-role env come from the mapper', () {
      final lines = File('lib/main.dart').readAsLinesSync();
      final checks = <String, RegExp>{
        // setDockIcon(<expr>) — the arg is a wire value, never a display word.
        'setDockIcon(': RegExp(r'setDockIcon\(\s*roleWire\('),
        // env['OBSERVER_REVIEW_SPAWN_ROLE'] = <expr>;
        "OBSERVER_REVIEW_SPAWN_ROLE'] =": RegExp(r'=\s*roleWire\('),
      };
      final bad = <String>[];
      final seen = <String, int>{for (final k in checks.keys) k: 0};
      for (var i = 0; i < lines.length; i++) {
        final t = lines[i].trimLeft();
        if (t.startsWith('//')) continue;
        // The declaration of setDockIcon itself is not a call site.
        if (t.contains('setDockIcon(String ')) continue;
        for (final entry in checks.entries) {
          if (!t.contains(entry.key)) continue;
          seen[entry.key] = seen[entry.key]! + 1;
          if (!entry.value.hasMatch(t)) bad.add('lib/main.dart:${i + 1}: $t');
        }
      }
      // Non-vacuity: both surfaces must actually be present in main.dart — if a
      // refactor moves them, this fails loudly rather than passing on an empty scan.
      expect(seen['setDockIcon(']!, greaterThanOrEqualTo(2),
          reason: 'both dock-icon call sites must be seen');
      expect(seen["OBSERVER_REVIEW_SPAWN_ROLE'] ="]!, greaterThanOrEqualTo(1),
          reason: 'the spawn-role env write must be seen');
      expect(bad, isEmpty,
          reason: 'these wire positions must be fed by roleWire(), not a literal '
              'or a display word:\n${bad.join("\n")}');
    });
  });
}
