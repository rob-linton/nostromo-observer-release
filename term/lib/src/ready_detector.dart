/// Marks the pane "ready" once Claude's TUI has had a chance to draw its
/// prompt UI. The original "stable prompt" idea (wait for 500 ms of idle
/// output after seeing a prompt marker) doesn't work in practice because
/// Claude continuously redraws its status line / spinner — there's never an
/// idle window. So instead we use a settle-timer: after we've seen *any*
/// prompt marker, wait a fixed delay then mark ready, regardless of further
/// output.
///
/// The markers we look for:
///   - `❯` chevron (the input prompt)
///   - `╭`, `╰`, `│` (rounded prompt frame; appears on launch)
///   - `bypass permissions` (only when --dangerously-skip-permissions is on)
///   - `tokens` (the trailing token-count footer)
/// Any one is enough.
library;

import 'dart:async';

class ReadyDetector {
  static const _settle = Duration(milliseconds: 2500);

  Timer? _timer;
  bool _ready = false;
  final void Function() _onReady;

  ReadyDetector(this._onReady);

  void observe(String chunk) {
    if (_ready) return;
    if (!_containsMarker(chunk)) return;
    _timer ??= Timer(_settle, _markReady);
  }

  void _markReady() {
    if (_ready) return;
    _ready = true;
    _onReady();
  }

  bool get isReady => _ready;

  void dispose() {
    _timer?.cancel();
  }

  bool _containsMarker(String s) {
    return s.contains('❯') ||
        s.contains('╭') ||
        s.contains('╰') ||
        s.contains('│') ||
        s.contains('bypass permissions') ||
        s.contains('tokens');
  }
}
