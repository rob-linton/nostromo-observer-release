// C2 live proof of the operator's hard condition: spawn a real headless
// worker, drive one turn, kill it, and verify NOTHING survives (no orphan in
// claude's process group) and NOTHING zombies. Pure Dart (no Flutter) — run:
//   dart run tool/headless_kill_probe.dart
import 'dart:async';
import 'dart:io';
import 'package:term/src/effort.dart';
import 'package:term/src/headless_worker.dart';

Future<bool> _alive(int pid) async {
  final r = await Process.run('ps', ['-o', 'stat=', '-p', '$pid']);
  return (r.stdout as String).trim().isNotEmpty;
}

Future<bool> _zombie(int pid) async {
  final r = await Process.run('ps', ['-o', 'stat=', '-p', '$pid']);
  return (r.stdout as String).trim().startsWith('Z');
}

// Any process still in claude's process group (== survivors of the group-kill).
Future<List<String>> _groupMembers(int pgid) async {
  final r = await Process.run('pgrep', ['-g', '$pgid']);
  final out = (r.stdout as String).trim();
  return out.isEmpty ? const [] : out.split('\n');
}

Future<void> main() async {
  if (!const bool.fromEnvironment('NOSTROMO_LIVE_OPT_IN')) return;
  final cwd = Directory.systemTemp.createTempSync('hl-kill-probe').path;
  final w = HeadlessWorker(
      cwd: cwd, marker: 'killprobe-$pid', effort: kDefaultSpawnEffort);
  stderr.writeln('spawn headless worker in $cwd');
  if (!await w.start(env: Map.of(Platform.environment))) {
    stderr.writeln('FAIL: could not start');
    exit(1);
  }
  final done = Completer<void>();
  final sub = w.events.listen((e) {
    if (e is HeadlessInit) {
      stderr.writeln('  init: session=${e.sessionId.substring(0, 8)} leaderPid=${w.groupLeaderPid}');
    } else if (e is HeadlessAssistant && e.text.trim().isNotEmpty) {
      stderr.writeln('  assistant: ${e.text.trim()}');
    } else if (e is HeadlessResult) {
      stderr.writeln('  result: is_error=${e.isError} cost=\$${e.costUsd.toStringAsFixed(4)}');
      if (!done.isCompleted) done.complete();
    }
  });
  // Send the first turn immediately — claude emits `init` only AFTER it receives
  // the first stdin user message (waiting for init here would deadlock).
  stderr.writeln('  leaderPid=${w.groupLeaderPid}; sending turn…');
  w.sendTurn('Reply with exactly the word PONG and nothing else. Do not use any tools.');
  await done.future.timeout(const Duration(seconds: 60), onTimeout: () {
    stderr.writeln('  (turn timed out — killing anyway)');
  });

  final cpid = w.groupLeaderPid;
  stderr.writeln('killing worker (leaderPid=$cpid, group=${cpid == null ? "?" : -cpid}) ...');
  final code = await w.stop();
  await sub.cancel();
  stderr.writeln('stop() -> exit=$code');
  await Future<void>.delayed(const Duration(milliseconds: 600));

  if (cpid == null) {
    stderr.writeln('WARN: never discovered claude pid; cannot verify group. (setid/pgrep issue)');
    exit(3);
  }
  final alive = await _alive(cpid);
  final zombie = await _zombie(cpid);
  final survivors = await _groupMembers(cpid);
  stderr.writeln('POST-KILL: claudePid alive=$alive zombie=$zombie group_survivors=$survivors');
  if (!alive && !zombie && survivors.isEmpty) {
    stderr.writeln('PASS: no survivors, no zombie, whole group reaped');
    exit(0);
  }
  stderr.writeln('FAIL: survivors or zombie remain');
  exit(2);
}
