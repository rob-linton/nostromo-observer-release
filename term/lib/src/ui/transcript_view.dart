/// C3 (Phase C): the HYBRID render for a headless worker (Model A) — the console
/// from the approved mockup. A status header (the at-a-glance semantic state that
/// no other surface shows) over structured turn cards: assistant text, ⚙ tool
/// cards that expand to VERBATIM output (trust: the raw executed bytes, not the
/// agent's claim), and live token-streaming for the visible worker (D2).
///
/// Fed by `HeadlessWorker.events` via `TranscriptModel`. Deliberately NOT a raw
/// terminal: stream-json is a post-TUI feed (no spinners/redraws to recover), so
/// structure is the win. Kept readable (not phosphor-green) per the repo-fit
/// review; the green CRT chrome stays on the frame/sidebar.
library;

import 'dart:async';

import 'package:flutter/material.dart';

import '../effort.dart';
import '../headless_worker.dart';
import 'mono_font.dart';

/// The worker's live semantic state — the header badge. This is what /tick
/// computes and what the operator reads when they pop the window open.
enum WorkerState { starting, working, idle, error, done }

sealed class _Item {}

class _AssistantItem extends _Item {
  final StringBuffer text = StringBuffer();
  bool streaming;
  _AssistantItem({this.streaming = false});
}

class _ToolItem extends _Item {
  final String name;
  final Map<String, dynamic> input;
  final List<String> output = [];
  bool expanded = false;
  _ToolItem(this.name, [this.input = const {}]);
}

/// A turn injected into the worker (controller `send_input` → broker `Input`, or a
/// term bootstrap inject). `claude` never echoes the user turn on stdout, so this
/// is the ONLY place the operator can see WHAT was sent (GAP 2).
class _UserItem extends _Item {
  final String prompt;
  _UserItem(this.prompt);
}

class _ResultItem extends _Item {
  final bool isError;
  final double costUsd;
  final String? summary;
  _ResultItem(this.isError, this.costUsd, this.summary);
}

/// Accumulates HeadlessEvents into renderable items + derived status/meta.
class TranscriptModel extends ChangeNotifier {
  final List<_Item> _items = [];

  /// Token deltas arrive dozens of times a second while a visible worker
  /// streams; each notification rebuilds the view and re-lays-out the growing
  /// message. Deltas are coalesced to at most one notification per
  /// [deltaNotifyInterval] (~15 Hz); any other event notifies at once.
  static const Duration deltaNotifyInterval = Duration(milliseconds: 66);
  Timer? _deltaNotify;

  void _notifyNow() {
    _deltaNotify?.cancel();
    _deltaNotify = null;
    notifyListeners();
  }

  @override
  void dispose() {
    _deltaNotify?.cancel();
    super.dispose();
  }

  WorkerState state = WorkerState.starting;
  String model = '';
  String sessionId = '';
  double totalCostUsd = 0;
  int turns = 0;
  int contextTokens = 0; // last turn's input tokens ≈ current context size
  // Term-provided identity (not in the stream): login, host, folder, branch, effort.
  String login = '';
  String host = '';
  String folder = '';
  String branch = '';
  String effort = '';

  /// Set the term-side header identity (login/host/folder/branch/effort). Called
  /// by the term once known; branch may be refreshed later.
  void setHeaderInfo({
    String? login,
    String? host,
    String? folder,
    String? branch,
    String? effort,
  }) {
    if (login != null) this.login = login;
    if (host != null) this.host = host;
    if (folder != null) this.folder = folder;
    if (branch != null) this.branch = branch;
    if (effort != null) this.effort = effort;
    notifyListeners();
  }

  /// Call when a turn is injected into the worker (before events arrive), so the
  /// header flips to WORKING immediately AND the operator can see the prompt that
  /// was sent — `claude` never echoes the user turn on stdout (GAP 2). Records the
  /// prompt as a distinct `↦ TURN` card.
  void noteTurnSent(String prompt) {
    if (prompt.trim().isNotEmpty) _items.add(_UserItem(prompt));
    state = WorkerState.working;
    notifyListeners();
  }

  void ingest(HeadlessEvent e) {
    final prevState = state;
    switch (e) {
      case HeadlessInit(:final sessionId, :final model):
        this.sessionId = sessionId;
        this.model = model;
        if (state == WorkerState.starting) state = WorkerState.idle;
      case HeadlessAssistant(:final text, :final toolUses):
        state = WorkerState.working;
        // Close any open streaming item; commit the final text.
        if (text.trim().isNotEmpty) {
          final a = _AssistantItem();
          a.text.write(text);
          _items.add(a);
        }
        for (final t in toolUses) {
          _items.add(_ToolItem(t.name, t.input));
        }
      case HeadlessDelta(:final text):
        state = WorkerState.working;
        final last = _items.isNotEmpty ? _items.last : null;
        if (last is _AssistantItem && last.streaming) {
          last.text.write(text);
        } else {
          final a = _AssistantItem(streaming: true)..text.write(text);
          _items.add(a);
        }
      case HeadlessUser():
        // tool_result — attach to the most recent tool card as its output.
        break;
      case HeadlessResult(:final isError, :final costUsd, :final result, :final raw):
        // Finalize any streaming assistant item.
        for (final it in _items) {
          if (it is _AssistantItem) it.streaming = false;
        }
        turns += 1;
        totalCostUsd += costUsd;
        // The header's effort tracks the worker's REAL level: the reply to the
        // opening `/effort current` turn, and to every `/effort <level>` the
        // controller relays ("Set effort level to …").
        final reported = result == null ? null : effortFromResultText(result);
        if (reported != null) effort = reported;
        state = isError ? WorkerState.error : WorkerState.idle;
        // Context ≈ the last turn's input tokens (incl. cached), which is the
        // whole conversation fed to the model.
        final usage = raw['usage'];
        if (usage is Map) {
          final inTok = (usage['input_tokens'] as num?)?.toInt() ?? 0;
          final cacheRead = (usage['cache_read_input_tokens'] as num?)?.toInt() ?? 0;
          final cacheCreate =
              (usage['cache_creation_input_tokens'] as num?)?.toInt() ?? 0;
          final t = inTok + cacheRead + cacheCreate;
          if (t > 0) contextTokens = t;
        }
        _items.add(_ResultItem(isError, costUsd, result));
      case HeadlessRateLimit():
        break; // header/usage only; not a transcript line
      case HeadlessOther():
        break;
    }
    switch (e) {
      case HeadlessDelta():
        // A state flip (idle → working) shows at once; the text itself is
        // coalesced.
        if (state != prevState) {
          _notifyNow();
        } else {
          _deltaNotify ??= Timer(deltaNotifyInterval, _notifyNow);
        }
      case HeadlessUser() || HeadlessRateLimit() || HeadlessOther():
        // Nothing visible changed unless the state did.
        if (state != prevState) _notifyNow();
      default:
        _notifyNow();
    }
  }

  /// Append verbatim tool output (from the term, which sees tool_result payloads
  /// on the raw stream) to the most recent tool card.
  void appendToolOutput(String line) {
    for (var i = _items.length - 1; i >= 0; i--) {
      final it = _items[i];
      if (it is _ToolItem) {
        it.output.add(line);
        notifyListeners();
        return;
      }
    }
  }
}

// ---- palette (readable transcript on a dark ground; NOT phosphor-green) -----
const _bg = Color(0xFF0A0E0C);
const _card = Color(0xFF0E1613);
const _line = Color(0xFF14361F);
const _ink = Color(0xFFDCEBE0);
const _ink2 = Color(0xFFA9C4B2);
const _dim = Color(0xFF6F9E7E);
const _bright = Color(0xFF00FF66);
const _amber = Color(0xFFE5C100);
const _red = Color(0xFFFF6B5C);

class TranscriptView extends StatefulWidget {
  final TranscriptModel model;
  final String label;
  const TranscriptView({super.key, required this.model, required this.label});

  @override
  State<TranscriptView> createState() => _TranscriptViewState();
}

class _TranscriptViewState extends State<TranscriptView> {
  final _scroll = ScrollController();

  @override
  void initState() {
    super.initState();
    widget.model.addListener(_onChange);
  }

  @override
  void dispose() {
    widget.model.removeListener(_onChange);
    _scroll.dispose();
    super.dispose();
  }

  bool _scrollQueued = false;

  void _onChange() {
    if (!mounted) return;
    setState(() {});
    // Autoscroll to the newest item — one post-frame callback per frame, not
    // one per notification.
    if (_scrollQueued) return;
    _scrollQueued = true;
    WidgetsBinding.instance.addPostFrameCallback((_) {
      _scrollQueued = false;
      if (_scroll.hasClients) {
        _scroll.jumpTo(_scroll.position.maxScrollExtent);
      }
    });
  }

  (String, Color) _badge(WorkerState s) => switch (s) {
        WorkerState.starting => ('STARTING', _dim),
        WorkerState.working => ('WORKING', _amber),
        WorkerState.idle => ('IDLE', _dim),
        WorkerState.error => ('ERROR', _red),
        WorkerState.done => ('DONE', _bright),
      };

  @override
  Widget build(BuildContext context) {
    final m = widget.model;
    final (badge, color) = _badge(m.state);
    return Container(
      color: _bg,
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.stretch,
        children: [
          _header(m, badge, color),
          Expanded(
            child: m._items.isEmpty
                ? Center(
                    child: Text('awaiting first turn',
                        style: _mono(_dim, 12)))
                : ListView.builder(
                    controller: _scroll,
                    padding: const EdgeInsets.fromLTRB(14, 12, 14, 16),
                    itemCount: m._items.length,
                    itemBuilder: (_, i) => _renderItem(m._items[i]),
                  ),
          ),
        ],
      ),
    );
  }

  static String _fmtTokens(int t) =>
      t >= 1000 ? '${(t / 1000).toStringAsFixed(t >= 10000 ? 0 : 1)}k' : '$t';

  Widget _header(TranscriptModel m, String badge, Color color) {
    // Line 1 — identity, matching the controller's status line:
    // login@host · folder · branch
    final loginHost = m.login.isEmpty
        ? m.host
        : (m.host.isEmpty ? m.login : '${m.login}@${m.host}');
    final identity = [
      if (loginHost.isNotEmpty) loginHost,
      if (m.folder.isNotEmpty) m.folder,
      if (m.branch.isNotEmpty) m.branch,
    ].join('  ·  ');
    // Line 2 — model · effort · turn · context · cost · session
    final metrics = [
      if (m.model.isNotEmpty) m.model,
      if (m.effort.isNotEmpty) m.effort,
      'turn ${m.turns}',
      if (m.contextTokens > 0) 'ctx ${_fmtTokens(m.contextTokens)}',
      '\$${m.totalCostUsd.toStringAsFixed(4)}',
      if (m.sessionId.isNotEmpty)
        'sess ${m.sessionId.substring(0, m.sessionId.length.clamp(0, 8))}',
    ].join('  ·  ');
    return Container(
      padding: const EdgeInsets.symmetric(horizontal: 14, vertical: 8),
      decoration: const BoxDecoration(
        color: Color(0xFF041F0E),
        border: Border(bottom: BorderSide(color: _line)),
      ),
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.stretch,
        children: [
          Row(children: [
            Container(
              padding: const EdgeInsets.symmetric(horizontal: 9, vertical: 3),
              decoration: BoxDecoration(
                border: Border.all(color: color),
                borderRadius: BorderRadius.circular(4),
              ),
              child: Row(mainAxisSize: MainAxisSize.min, children: [
                Container(
                    width: 8,
                    height: 8,
                    decoration:
                        BoxDecoration(color: color, shape: BoxShape.circle)),
                const SizedBox(width: 7),
                Text(badge,
                    style:
                        _mono(color, 12, weight: FontWeight.w700, spacing: 1)),
              ]),
            ),
            const SizedBox(width: 12),
            Expanded(
              child: Text(identity,
                  style: _mono(_ink2, 11),
                  maxLines: 1,
                  overflow: TextOverflow.ellipsis),
            ),
          ]),
          const SizedBox(height: 3),
          Text(metrics,
              style: _mono(_dim, 10.5),
              maxLines: 1,
              overflow: TextOverflow.ellipsis),
        ],
      ),
    );
  }

  Widget _renderItem(_Item it) {
    switch (it) {
      case _UserItem():
        return Container(
          margin: const EdgeInsets.only(bottom: 14),
          padding: const EdgeInsets.symmetric(horizontal: 12, vertical: 8),
          decoration: BoxDecoration(
            color: _card,
            border: Border(left: BorderSide(color: _amber, width: 3)),
          ),
          child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
            Text('↦ TURN', style: _mono(_amber, 10, spacing: 1.5)),
            const SizedBox(height: 4),
            SelectableText(it.prompt,
                style: const TextStyle(color: _ink, fontSize: 13, height: 1.5)),
          ]),
        );
      case _AssistantItem():
        return Padding(
          padding: const EdgeInsets.only(bottom: 14),
          child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
            Row(children: [
              Text('▸ ASSISTANT', style: _mono(_dim, 10, spacing: 1.5)),
              if (it.streaming) ...[
                const SizedBox(width: 8),
                Text('streaming', style: _mono(_amber, 10)),
              ],
            ]),
            const SizedBox(height: 4),
            // Plain Text while streaming (cheaper to re-lay-out every update);
            // selectable once the message is final.
            if (it.streaming)
              Text(it.text.toString(),
                  style: const TextStyle(color: _ink, fontSize: 14, height: 1.5))
            else
              SelectableText(it.text.toString(),
                  style: const TextStyle(color: _ink, fontSize: 14, height: 1.5)),
          ]),
        );
      case _ToolItem():
        return _toolCard(it);
      case _ResultItem():
        final c = it.isError ? _red : _dim;
        return Padding(
          padding: const EdgeInsets.only(bottom: 14),
          child: Text(
            '[result] ${it.isError ? "ERROR" : "ok"} · \$${it.costUsd.toStringAsFixed(4)}'
            '${it.summary != null ? " — ${it.summary}" : ""}',
            style: _mono(c, 11),
          ),
        );
    }
  }

  Widget _toolCard(_ToolItem it) {
    final preview = _toolPreview(it.name, it.input);
    final fullInput = _toolInputFull(it.name, it.input);
    // Expandable when there's any detail to reveal (full input OR verbatim output).
    final hasDetail = fullInput.isNotEmpty || it.output.isNotEmpty;
    return Container(
      margin: const EdgeInsets.only(bottom: 10),
      decoration: BoxDecoration(
        color: _card,
        border: Border.all(color: _line),
        borderRadius: BorderRadius.circular(6),
      ),
      child: Column(crossAxisAlignment: CrossAxisAlignment.stretch, children: [
        InkWell(
          onTap: !hasDetail
              ? null
              : () => setState(() => it.expanded = !it.expanded),
          child: Padding(
            padding: const EdgeInsets.fromLTRB(12, 8, 12, 8),
            child: Column(
                crossAxisAlignment: CrossAxisAlignment.start,
                children: [
                  Row(children: [
                    Text('⚙ ${it.name}',
                        style: _mono(_bright, 12, weight: FontWeight.w600)),
                    const Spacer(),
                    if (it.output.isNotEmpty)
                      Text('${it.output.length} lines',
                          style: _mono(_dim, 11)),
                    if (hasDetail) ...[
                      const SizedBox(width: 8),
                      Text(it.expanded ? '▾' : '▸', style: _mono(_dim, 11)),
                    ],
                  ]),
                  // GAP 1: a concise one-line INPUT preview, useful without
                  // expanding — so `⚙ Bash` shows its command at a glance.
                  if (preview.isNotEmpty) ...[
                    const SizedBox(height: 3),
                    Text(preview,
                        maxLines: 1,
                        overflow: TextOverflow.ellipsis,
                        style: _mono(_ink2, 11.5)),
                  ],
                ]),
          ),
        ),
        if (it.expanded && fullInput.isNotEmpty)
          Container(
            width: double.infinity,
            constraints: const BoxConstraints(maxHeight: 260),
            decoration: const BoxDecoration(
              color: Color(0xFF0B120E),
              border: Border(top: BorderSide(color: _line)),
            ),
            child: SingleChildScrollView(
              padding: const EdgeInsets.all(10),
              child: SelectableText(fullInput, style: _mono(_ink, 12)),
            ),
          ),
        if (it.expanded && it.output.isNotEmpty)
          Container(
            width: double.infinity,
            constraints: const BoxConstraints(maxHeight: 260),
            decoration: const BoxDecoration(
              color: Color(0xFF080D0A),
              border: Border(top: BorderSide(color: _line)),
            ),
            child: SingleChildScrollView(
              padding: const EdgeInsets.all(10),
              child: SelectableText(it.output.join('\n'),
                  style: _mono(_ink2, 12)),
            ),
          ),
      ]),
    );
  }

  /// GAP 1: a concise one-line preview of a tool's input, per tool kind.
  String _toolPreview(String name, Map<String, dynamic> input) {
    if (input.isEmpty) return '';
    String s(Object? v) => v?.toString() ?? '';
    switch (name) {
      case 'Bash':
        final cmd = s(input['command']).trim();
        final first = cmd.isEmpty ? '' : cmd.split('\n').first;
        final desc = s(input['description']).trim();
        return desc.isNotEmpty && first.isNotEmpty
            ? '$first   — $desc'
            : (first.isNotEmpty ? first : desc);
      case 'Edit':
      case 'MultiEdit':
      case 'Write':
        return s(input['file_path']);
      case 'Read':
        final p = s(input['file_path']);
        final off = input['offset'], lim = input['limit'];
        final range = (off != null || lim != null)
            ? '  [${s(off).isEmpty ? "0" : s(off)}..+${s(lim).isEmpty ? "?" : s(lim)}]'
            : '';
        return '$p$range';
      case 'Glob':
      case 'Grep':
        final pat = s(input['pattern']);
        final where = s(input['path']).isNotEmpty
            ? s(input['path'])
            : s(input['glob']);
        return where.isNotEmpty ? '$pat   in $where' : pat;
      default:
        // Unknown tool → first few key=value pairs on one line.
        return input.entries
            .take(3)
            .map((e) {
              final v = s(e.value).replaceAll('\n', ' ');
              return '${e.key}=${v.length > 40 ? "${v.substring(0, 40)}…" : v}';
            })
            .join('  ');
    }
  }

  /// GAP 1: the FULL input, shown on expand (above the verbatim output).
  String _toolInputFull(String name, Map<String, dynamic> input) {
    if (input.isEmpty) return '';
    String s(Object? v) => v?.toString() ?? '';
    switch (name) {
      case 'Bash':
        final b = StringBuffer();
        final desc = s(input['description']).trim();
        if (desc.isNotEmpty) b.writeln('# $desc');
        b.write(s(input['command']));
        return b.toString();
      case 'Edit':
        final b = StringBuffer()..writeln('file: ${s(input['file_path'])}');
        b
          ..writeln('--- old ---')
          ..writeln(s(input['old_string']))
          ..writeln('+++ new +++')
          ..write(s(input['new_string']));
        return b.toString();
      case 'Write':
        final b = StringBuffer()..writeln('file: ${s(input['file_path'])}');
        b.write(s(input['content']));
        return b.toString();
      default:
        // Pretty key: value for every field (arrays/objects stringified).
        return input.entries.map((e) => '${e.key}: ${s(e.value)}').join('\n');
    }
  }

  TextStyle _mono(Color c, double size,
          {FontWeight weight = FontWeight.w400, double spacing = 0}) =>
      TextStyle(
        fontFamily: kMonoFontFamily,
        fontFamilyFallback: kMonoFontFallback,
        color: c,
        fontSize: size,
        fontWeight: weight,
        letterSpacing: spacing,
      );
}
