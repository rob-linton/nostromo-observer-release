/// Model A (Phase C): the TERM owns a headless `claude` worker process and
/// bridges its stream-json to the broker — replacing the pty + screen-scraping
/// model for workers. See `nostromo-v3-phaseC-design.html`.
///
/// KILL / NO-ZOMBIE / NO-ORPHAN / NO-CROSS-HARNESS design (research-validated
/// 2026-09-03) — the operator's hard condition for Model A:
///  - Spawn through `setsid --wait` so `claude` is its OWN session/process-group
///    LEADER. Killing the GROUP (negative pid) reaps claude AND its Bash-tool
///    children in one shot; killing just claude's pid would orphan them.
///  - Normal Process mode (not detached) so `exitCode` is available AND the Dart
///    VM's background reaper thread collects the child — no zombies, even
///    unawaited. `await exitCode` observes the reap and confirms "really gone".
///  - Kill = group SIGTERM → grace → group SIGKILL → await exitCode.
///  - A unique per-(harness,worker) MARKER env var is injected so a backstop
///    reaper can identify THIS harness's own workers by `/proc/<pid>/environ`
///    and NEVER touch another login's or another clone's workers. Track, don't
///    sweep — never a `pkill -f 'claude…'`, never sudo.
///  - Interrupt (SIGINT) ends the current turn but KEEPS the session — distinct
///    from kill. (busy_stuck recovery, not shutdown.)
///  - A pty-less child gets NO kernel SIGHUP on window-close, so the owner MUST
///    call [stop] explicitly on window-close / dispose (there is no implicit
///    backstop like the pty had).
library;

import 'dart:async';
import 'dart:convert';
import 'dart:io';
import 'dart:typed_data';

import 'claude_args.dart';

/// One parsed event from the NDJSON stdout stream. `raw` keeps the full object
/// (the schema is undocumented and drifts — parse leniently). Mirrors the
/// broker's Rust `HeadlessEvent` (broker/src/headless.rs).
sealed class HeadlessEvent {
  const HeadlessEvent();
}

class HeadlessInit extends HeadlessEvent {
  final String sessionId, model, permissionMode;
  const HeadlessInit(this.sessionId, this.model, this.permissionMode);
}

/// One `tool_use` block from an assistant turn: the tool name AND its input
/// arguments (the input was previously dropped — the operator could see `⚙ Bash`
/// but not the command). `input` is the raw args map (`{}` if absent/malformed).
class ToolUse {
  final String name;
  final Map<String, dynamic> input;
  const ToolUse(this.name, this.input);
}

class HeadlessAssistant extends HeadlessEvent {
  final String text;
  final List<ToolUse> toolUses;
  final Map<String, dynamic> raw;
  const HeadlessAssistant(this.text, this.toolUses, this.raw);
}

class HeadlessUser extends HeadlessEvent {
  final Map<String, dynamic> raw;
  const HeadlessUser(this.raw);
}

class HeadlessDelta extends HeadlessEvent {
  final String text;
  const HeadlessDelta(this.text);
}

class HeadlessResult extends HeadlessEvent {
  final bool isError;
  final String? result;
  final double costUsd;
  final Map<String, dynamic> raw;
  const HeadlessResult(this.isError, this.result, this.costUsd, this.raw);
}

class HeadlessRateLimit extends HeadlessEvent {
  final Map<String, dynamic> raw;
  const HeadlessRateLimit(this.raw);
}

class HeadlessOther extends HeadlessEvent {
  final String kind;
  final Map<String, dynamic> raw;
  const HeadlessOther(this.kind, this.raw);
}

/// Parse one decoded NDJSON object into a [HeadlessEvent]. Pure + unit-tested
/// against real captured shapes (mirrors the Rust `parse_event`).
HeadlessEvent parseHeadlessEvent(Map<String, dynamic> v) {
  final t = v['type'] as String? ?? '';
  switch (t) {
    case 'system':
      final sub = v['subtype'] as String? ?? '';
      if (sub == 'init') {
        return HeadlessInit(
          v['session_id'] as String? ?? '',
          v['model'] as String? ?? '',
          v['permissionMode'] as String? ?? '',
        );
      }
      return HeadlessOther('system/$sub', v);
    case 'assistant':
      final (text, tools) = _extractAssistant(v);
      return HeadlessAssistant(text, tools, v);
    case 'user':
      return HeadlessUser(v);
    case 'stream_event':
      final delta = v['event']?['delta'];
      final text = (delta is Map && delta['text'] is String) ? delta['text'] as String : '';
      return HeadlessDelta(text);
    case 'result':
      return HeadlessResult(
        v['is_error'] == true,
        v['result'] as String?,
        (v['total_cost_usd'] as num?)?.toDouble() ?? 0.0,
        v,
      );
    case 'rate_limit_event':
      return HeadlessRateLimit(v);
    default:
      return HeadlessOther(t, v);
  }
}

/// Map a controller status-line model DISPLAY (e.g. `Opus 4.8`, `Sonnet 5`) to a
/// `/model` / `--model` argument, so a worker can inherit the controller's model
/// (operator directive 2026-09-03: "inherit whatever the controller is set to").
///
/// Returns `null` when the display can't be resolved with confidence — the caller
/// then passes NO `--model`, so the worker falls back to the account default
/// (settings.json / built-in). A null is always safe; a wrong id would fail the
/// worker's spawn, so we prefer "don't set it" over "guess wrong".
///
/// Resolution order:
///   1. Already a real id (`claude-<family>-…`) → pass through verbatim; a stray
///      `claude-*` token (a branch/dir name) is NOT a model → null.
///   2. Bare family alias (opus/…) or "default" → the lowercase alias.
///   3. `<Family> <version>` → a VERIFIED exact id from [_knownModelIds] if known,
///      else the family ALIAS (always valid, right family) — never a mechanically
///      guessed dashed id, which can be rejected (e.g. Haiku's real id carries a
///      date suffix) and would then fail the worker's spawn.
///
/// The `claude-<family>-` validation MIRRORS the broker's `model_display`
/// (broker/src/model_relay.rs) so both sides agree on what a valid id is. Live-
/// confirmed (DIRECTIVE #2): `/model claude-opus-4-8` headless echoes "Opus 4.8"
/// at $0; the display "Opus 4.8" appears ` · `-delimited on the status line.
///
/// Known display → exact id. Only `claude-opus-4-8` is live-confirmed; the others
/// are the documented ids. Extend as models are verified.
const Map<String, String> _knownModelIds = {
  'opus 4.8': 'claude-opus-4-8',
  'opus 5': 'claude-opus-5',
  'sonnet 5': 'claude-sonnet-5',
  'fable 5': 'claude-fable-5',
  'haiku 4.5': 'claude-haiku-4-5-20251001',
};

const Set<String> _modelFamilies = {'opus', 'sonnet', 'haiku', 'fable'};

String? resolveModelArg(String display) {
  final d = display.trim();
  if (d.isEmpty) return null;
  final lower = d.toLowerCase();
  // 1. A real model id (claude-<family>-…) passes through; any other claude-*
  //    token (a git branch, a cwd basename) is rejected — matches the broker.
  if (lower.startsWith('claude-')) {
    final rest = lower.substring('claude-'.length);
    final isModelId = _modelFamilies.any((f) => rest.startsWith('$f-'));
    return isModelId ? d : null;
  }
  // 2. Bare family alias, or the literal "default".
  if (_modelFamilies.contains(lower) || lower == 'default') return lower;
  // 3. "<Family> <version>": a verified exact id if we know it, else the family
  //    alias (right family, current version, always valid) — never a guessed id.
  final m = RegExp(r'^([A-Za-z]+)\s+([0-9]+(?:\.[0-9]+)*)$').firstMatch(d);
  if (m != null) {
    final family = m.group(1)!.toLowerCase();
    if (_modelFamilies.contains(family)) {
      final key = '$family ${m.group(2)}';
      return _knownModelIds[key] ?? family; // exact if known, else alias
    }
  }
  return null; // unknown → caller uses the account default (safe)
}

(String, List<ToolUse>) _extractAssistant(Map<String, dynamic> v) {
  final content = v['message']?['content'];
  if (content is String) return (content, const []);
  final buf = StringBuffer();
  final tools = <ToolUse>[];
  if (content is List) {
    for (final b in content) {
      if (b is! Map) continue;
      switch (b['type']) {
        case 'text':
          if (b['text'] is String) buf.write(b['text']);
        case 'tool_use':
          if (b['name'] is String) {
            // Carry the input args through so the transcript can show WHAT ran.
            final raw = b['input'];
            final input =
                raw is Map ? Map<String, dynamic>.from(raw) : <String, dynamic>{};
            tools.add(ToolUse(b['name'] as String, input));
          }
      }
    }
  }
  return (buf.toString(), tools);
}

/// A live headless `claude` worker process owned by the term (Model A).
class HeadlessWorker {
  final String cwd;

  /// Unique per-(harness,worker) ownership proof, injected as
  /// `NOSTROMO_WORKER_MARKER` so a reaper can identify THIS harness's workers.
  final String marker;

  /// D2: token-by-token deltas for the visible worker only.
  final bool partial;

  /// Reasoning effort, passed as `--effort` (parity with pty panes, which spawn
  /// with the same flag). The term passes the OBSERVER_TERM_EFFORT level
  /// (default `xhigh`; see `resolveSpawnEffort` in effort.dart). Empty = no
  /// `--effort` flag = the session/account default.
  ///
  /// This is the LAUNCH level; the worker then follows the XO's effort live via
  /// `/effort <level>` turns relayed by the broker (`effort_relay.rs`), the same
  /// way [model] follows the XO's model.
  final String effort;

  /// Model this worker inherits from the controller at spawn (a `/model` arg —
  /// a full id like `claude-opus-4-8` or an alias like `opus`). Passed as
  /// `--model`. Empty = the account default (settings.json / built-in). The
  /// model — unlike the effort — CAN change live via [setModel] when the
  /// controller's model changes (operator directive 2026-09-03).
  final String model;

  Process? _proc; // `setsid claude …`; setsid exec's in-place so this IS claude
  int? _groupLeaderPid; // claude's pid == its pgid == sid (its own group leader)
  bool _stopped = false;

  final _events = StreamController<HeadlessEvent>.broadcast();
  final _rawLines = StreamController<Uint8List>.broadcast();

  /// Parsed events (for local hybrid rendering).
  Stream<HeadlessEvent> get events => _events.stream;

  /// Raw NDJSON lines (newline-terminated) — shipped verbatim to the broker so
  /// the broker parses the transcript for read_screen (reuses the Rust parser).
  Stream<Uint8List> get rawLines => _rawLines.stream;

  /// claude's pid (== its process-group leader), once resolved.
  int? get groupLeaderPid => _groupLeaderPid;
  bool get isRunning => _proc != null && !_stopped;

  HeadlessWorker({
    required this.cwd,
    required this.marker,
    this.partial = false,
    required this.effort,
    this.model = '',
    this.harnessRoot,
  });

  /// The harness checkout, for the crew cost levers (cost_levers.dart); null
  /// launches without them.
  final String? harnessRoot;

  /// Spawn the worker. `env` is the child environment (the marker is added).
  /// Returns false if the process couldn't start.
  Future<bool> start({required Map<String, String> env}) async {
    // setsid: run claude in a NEW session so it's its own process-group leader
    // (kill the GROUP to reap claude + its Bash-tool children). setsid exec's
    // IN-PLACE here (the runner isn't a group leader), so _proc.pid IS claude.
    // macOS has no setsid binary → perl's POSIX::setsid does the same.
    final (exe, args) = sessionLeaderCommand(
      headlessClaudeArgs(
        effort: effort,
        model: model,
        partial: partial,
        harnessRoot: harnessRoot,
        // The term's own environment, as the pty path passes: `env` is the
        // child allowlist, which drops OBSERVER_TERM_CHORE_MODEL.
        env: Platform.environment,
      ),
      hasSetsid: !Platform.isMacOS,
    );
    try {
      _proc = await Process.start(
        exe,
        args,
        workingDirectory: cwd,
        includeParentEnvironment: false,
      environment: {...env, 'NOSTROMO_WORKER_MARKER': marker},
        // Normal mode: attached → exitCode available → VM auto-reaps (no zombie).
        mode: ProcessStartMode.normal,
      );
    } catch (_) {
      return false;
    }
    // Resolve the group leader: _proc.pid, verified to be its own pgid (== a new
    // session leader). Guarded so we can only ever group-kill claude's OWN new
    // group, never the term's process group.
    await _resolveGroupLeader(_proc!.pid);

    _proc!.stdout
        .transform(const Utf8Decoder(allowMalformed: true))
        .transform(const LineSplitter())
        .listen((line) {
      if (line.trim().isEmpty) return;
      // Ship the raw NDJSON line to the broker (verbatim; broker parses).
      _rawLines.add(Uint8List.fromList(utf8.encode('$line\n')));
      // Parse locally for rendering.
      try {
        final v = jsonDecode(line);
        if (v is Map<String, dynamic>) _events.add(parseHeadlessEvent(v));
      } catch (_) {/* tolerate a partial/garbled line */}
    }, onDone: () {
      if (!_events.isClosed) _events.close();
      if (!_rawLines.isClosed) _rawLines.close();
    });

    // Drain stderr (logs/warnings; must be drained or the pipe fills + blocks).
    _proc!.stderr
        .transform(const Utf8Decoder(allowMalformed: true))
        .transform(const LineSplitter())
        .listen((_) {});

    unawaited(_proc!.exitCode.then((_) => _stopped = true));
    return true;
  }

  /// Confirm `procPid` is its OWN process-group leader (pgid == pid == a new
  /// session setsid created) and distinct from the term's own group, then adopt
  /// it as the group root. This is the safety gate: `_groupLeaderPid` is only
  /// ever set to a verified new-session leader, so `killPid(-_groupLeaderPid)`
  /// can never hit the term's process group.
  Future<void> _resolveGroupLeader(int procPid) async {
    final ownPgid = await _pgidOf(pid); // this (term) process's own group
    for (var i = 0; i < 20 && _groupLeaderPid == null && !_stopped; i++) {
      final pg = await _pgidOf(procPid);
      if (pg != null && pg == procPid && pg != ownPgid && pg > 1) {
        _groupLeaderPid = procPid;
        return;
      }
      await Future<void>.delayed(const Duration(milliseconds: 50));
    }
  }

  static Future<int?> _pgidOf(int p) async {
    try {
      final r = await Process.run('ps', ['-o', 'pgid=', '-p', '$p']);
      return int.tryParse((r.stdout as String).trim());
    } catch (_) {
      return null;
    }
  }

  /// Send one user turn to claude's stdin (newline-terminated + flushed).
  /// Returns false if the worker isn't accepting input (stopped, or its stdin
  /// broke because the process exited between turns) — guarded so a dead worker
  /// can never throw out of the caller's inbound handler.
  bool sendTurn(String text) {
    final p = _proc;
    if (p == null || _stopped) return false;
    final msg = jsonEncode({
      'type': 'user',
      'message': {'role': 'user', 'content': text},
      'parent_tool_use_id': null,
    });
    try {
      p.stdin.add(utf8.encode('$msg\n'));
      unawaited(p.stdin.flush().catchError((_) {}));
      return true;
    } catch (_) {
      // stdin closed/broken (process exited); the exitCode handler will flip
      // _stopped — treat as not-delivered rather than crashing the caller.
      return false;
    }
  }

  /// Change the running worker's model LIVE (operator directive 2026-09-03: the
  /// model, unlike the effort, may change when the controller's does). Sends
  /// `/model <arg>` as a turn — a slash command, honored by the headless CLI and
  /// billed $0 (proven for `/effort` headless). `arg` is a full id
  /// (`claude-opus-4-8`) or an alias (`opus`). Returns false if not delivered
  /// (worker stopped / stdin broken) — see [sendTurn].
  bool setModel(String arg) {
    if (arg.isEmpty) return false;
    return sendTurn('/model $arg');
  }

  /// Write one raw stream-json line to claude's stdin, e.g. the broker's
  /// `{"type":"control_request",...,"request":{"subtype":"interrupt"}}`, which
  /// stops the current turn and KEEPS the session. Never signal the process
  /// instead: SIGINT makes `claude -p` exit (2026-11-05, six workers killed).
  /// Returns false if not delivered (see [sendTurn]).
  bool sendControlLine(String line) {
    final p = _proc;
    if (p == null || _stopped || line.isEmpty) return false;
    try {
      p.stdin.add(utf8.encode('$line\n'));
      unawaited(p.stdin.flush().catchError((_) {}));
      return true;
    } catch (_) {
      return false;
    }
  }

  /// Kill the whole worker: group SIGTERM → grace → group SIGKILL → await
  /// exitCode (reap). The negative pid signals claude's process GROUP so its
  /// Bash-tool children die too; the awaited exitCode confirms teardown (with
  /// in-place `setsid` exec, `_proc` IS claude so its exitCode is authoritative).
  Future<int?> stop({Duration grace = const Duration(seconds: 3)}) async {
    _stopped = true;
    final p = _proc;
    if (p == null) return null;
    final g = _groupLeaderPid;
    if (g != null) {
      Process.killPid(-g, ProcessSignal.sigterm); // whole group
    } else {
      p.kill(ProcessSignal.sigterm); // fallback: the direct child only
    }
    try {
      return await p.exitCode.timeout(grace);
    } on TimeoutException {
      if (g != null) {
        Process.killPid(-g, ProcessSignal.sigkill);
      } else {
        p.kill(ProcessSignal.sigkill);
      }
      return await p.exitCode; // VM reaps; completes when it's really gone
    }
  }
}
