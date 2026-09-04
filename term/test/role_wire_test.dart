// S0.5 (Dart half) — the wire-freeze tripwire for the XO/Crew rename (§9.3).
//
// The display strings became XO / CREW, but every hop between the term, the
// broker and the bridge keys on the byte strings `controller` / `worker`. This
// test pins the register body — the one place the term writes a role onto the
// wire — so a future display-rename cannot silently change what is serialised.
// Its Rust counterpart (`serde_json::to_string(&Role::Controller) ==
// "\"controller\""`) is w1's; together they are the S0.5 pin pair.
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
  });
}
