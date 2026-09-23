// D3 (Phase C, C4 gate): does a LONG-LIVED headless `claude` honor a mid-session
// credentials swap, or use the token it cached at startup? This decides C4:
//   turn-2-after-swap WORKS  -> cached token (swap NOT honored) -> BOUNCE on failover
//   turn-2-after-swap FAILS  -> re-reads creds each turn        -> hot-swap possible
//
// SAFE + isolated: uses CLAUDE_SECURESTORAGE_CONFIG_DIR (overrides ONLY the creds
// path) pointing at a temporary synthetic fixture — the controller's ~/.claude is
// never touched. Run:  dart run tool/headless_d3_creds_probe.dart
import 'dart:async';
import 'dart:io';
import 'package:term/src/effort.dart';
import 'package:term/src/headless_worker.dart';

Future<HeadlessResult?> _driveTurn(HeadlessWorker w, String prompt,
    {Duration timeout = const Duration(seconds: 60)}) async {
  final c = Completer<HeadlessResult?>();
  final sub = w.events.listen((e) {
    if (e is HeadlessResult && !c.isCompleted) c.complete(e);
  });
  w.sendTurn(prompt);
  final r = await c.future.timeout(timeout, onTimeout: () => null);
  await sub.cancel();
  return r;
}

Future<void> main() async {
  if (!const bool.fromEnvironment('NOSTROMO_LIVE_OPT_IN')) return;
  // The review probe models both transitions with synthetic values only.
  final cfg = Directory(Directory.systemTemp.createTempSync('d3-creds').path);
  final credFile = File('${cfg.path}/.credentials.json');
  credFile.writeAsStringSync('{"claudeAiOauth":{"accessToken":"synthetic-first"}}');
  final cwd = Directory.systemTemp.createTempSync('d3-cwd').path;

  final env = <String, String>{'HOME': cfg.path, 'CLAUDE_CONFIG_DIR': cfg.path}
    ..['CLAUDE_SECURESTORAGE_CONFIG_DIR'] = cfg.path;
  final w = HeadlessWorker(
      cwd: cwd, marker: 'd3probe-$pid', effort: kDefaultSpawnEffort);
  stderr.writeln('spawn worker with isolated creds at ${cfg.path}');
  if (!await w.start(env: env)) {
    stderr.writeln('FAIL: could not start');
    exit(1);
  }

  // Turn 1 — valid creds. Confirms the isolated creds + the token work.
  final r1 = await _driveTurn(w, 'Reply with exactly PONG1 and nothing else. No tools.');
  stderr.writeln('TURN 1 (valid creds): is_error=${r1?.isError} result=${r1?.result}');
  if (r1 == null || r1.isError) {
    stderr.writeln('INCONCLUSIVE: turn 1 failed — isolated creds path may be wrong (CLAUDE_SECURESTORAGE_CONFIG_DIR not honored?).');
    await w.stop();
    cfg.deleteSync(recursive: true);
    exit(3);
  }

  // Swap the isolated creds to a GARBAGE token, mid-session.
  credFile.writeAsStringSync(
      '{"claudeAiOauth":{"accessToken":"synthetic-inert-value","refreshToken":"garbage","expiresAt":9999999999999,"scopes":["user:inference"]}}');
  stderr.writeln('--- swapped isolated creds -> GARBAGE token (mid-session) ---');

  // Turn 2 — on the SAME running process, creds now garbage.
  final r2 = await _driveTurn(w, 'Reply with exactly PONG2 and nothing else. No tools.');
  stderr.writeln('TURN 2 (after garbage swap): is_error=${r2?.isError} result=${r2?.result}');

  stderr.writeln('==================== D3 VERDICT ====================');
  if (r2 != null && !r2.isError) {
    stderr.writeln('CACHED: the running process used its STARTUP token — the mid-session');
    stderr.writeln('creds swap was NOT honored. => C4 = BOUNCE the worker on failover');
    stderr.writeln('(restart with --resume <session_id>), staggered <=2 at a time.');
  } else {
    stderr.writeln('RE-READ: turn 2 failed on garbage creds — the process re-reads creds');
    stderr.writeln('each turn. => C4 hot-swap is POSSIBLE (swap the file, no bounce).');
  }
  stderr.writeln('====================================================');

  await w.stop();
  cfg.deleteSync(recursive: true);
  try { Directory(cwd).deleteSync(recursive: true); } catch (_) {}
  exit(0);
}
