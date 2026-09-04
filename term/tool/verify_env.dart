// Standalone verification of buildEnvAllowlist (the controller MCP-URL injection
// added for multi-instance support). Pure dart:io — does NOT pull in flutter/
// xterm, so it runs under `dart run tool/verify_env.dart` regardless of the
// Flutter GUI toolchain state.
//
// This is a CLI verifier whose whole output IS stdout, so print is intended.
// ignore_for_file: avoid_print
import 'package:term/src/env.dart';

int _failures = 0;
void check(String name, bool ok) {
  print('${ok ? "PASS" : "FAIL"}: $name');
  if (!ok) _failures++;
}

void main() {
  if (!const bool.fromEnvironment('NOSTROMO_LIVE_OPT_IN')) return;
  // Controller: gets token + broker URL + derived MCP URL.
  final c = buildEnvAllowlist(
    paneId: 'pane-c',
    isController: true,
    brokerToken: 'TOK123',
    brokerBaseUrl: 'http://127.0.0.1:8911',
  );
  check('controller has OBSERVER_TERM_TOKEN', c['OBSERVER_TERM_TOKEN'] == 'TOK123');
  check('controller OBSERVER_TERM_BROKER_URL == broker base',
      c['OBSERVER_TERM_BROKER_URL'] == 'http://127.0.0.1:8911');
  check('controller NOSTROMO_BROKER_MCP_URL == base + /mcp',
      c['NOSTROMO_BROKER_MCP_URL'] == 'http://127.0.0.1:8911/mcp');

  // Trailing slash on the base must not double up.
  final cs = buildEnvAllowlist(
    paneId: 'pane-c2',
    isController: true,
    brokerToken: 'T',
    brokerBaseUrl: 'http://127.0.0.1:8919/',
  );
  check('trailing-slash base yields single /mcp',
      cs['NOSTROMO_BROKER_MCP_URL'] == 'http://127.0.0.1:8919/mcp');

  // Worker: NO MCP, NO token, NO broker URL (workers can't inject).
  final w = buildEnvAllowlist(
    paneId: 'pane-w',
    isController: false,
    brokerToken: 'TOK123',
    brokerBaseUrl: 'http://127.0.0.1:8911',
  );
  check('worker has NO OBSERVER_TERM_TOKEN', !w.containsKey('OBSERVER_TERM_TOKEN'));
  check('worker has NO OBSERVER_TERM_BROKER_URL', !w.containsKey('OBSERVER_TERM_BROKER_URL'));
  check('worker has NO NOSTROMO_BROKER_MCP_URL', !w.containsKey('NOSTROMO_BROKER_MCP_URL'));
  check('worker still has pane id', w['OBSERVER_TERM_PANE_ID'] == 'pane-w');

  // Controller without a broker URL (bare flutter run) must not crash / inject.
  final cnobroker = buildEnvAllowlist(
    paneId: 'pane-c3', isController: true, brokerToken: 'T');
  check('controller w/o brokerBaseUrl omits MCP URL',
      !cnobroker.containsKey('NOSTROMO_BROKER_MCP_URL'));

  print(_failures == 0
      ? '\nALL CHECKS PASSED'
      : '\n$_failures CHECK(S) FAILED');
}
