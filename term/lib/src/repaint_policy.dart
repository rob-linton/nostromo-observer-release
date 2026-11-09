/// How often pty output is flushed into xterm.dart, and so how often the
/// terminal window repaints.
///
/// Every flush repaints the whole window. On the shared Linux box there is no
/// GPU: Flutter renders through Mesa llvmpipe, so one repaint costs tens of
/// milliseconds of CPU across six rasteriser threads. Claude's TUI redraws its
/// spinner and its background-agent rows (timers, token counts) 10 to 18 times
/// a second while it works or has agents running, which is most of the XO's
/// day. Flushing every redraw kept the controller term at 60 to 200% CPU
/// (backlog `term-controller-cpu-burn`; measured 2026-11-09).
///
/// So sustained output is paced by who is looking:
/// - output after a quiet spell (a lone status redraw, a keystroke echo)
///   flushes on the next frame, [quietDelay];
/// - while the operator is typing (a key within [interactiveHoldMs]),
///   sustained output flushes at most every [interactiveInterval] (~30 fps);
/// - otherwise, unattended, at most every [unattendedInterval] (5 fps), which
///   still shows the spinner and streamed text moving.
///
/// Pure so the pacing can be pinned by a test without a pty or a window.
library;

class TermFlushPolicy {
  TermFlushPolicy._();

  /// Output after a quiet spell flushes this soon: about one frame.
  static const quietDelay = Duration(milliseconds: 16);

  /// The minimum gap between flushes while the operator is typing.
  static const interactiveInterval = Duration(milliseconds: 33);

  /// The minimum gap between flushes when nobody has typed recently.
  static const unattendedInterval = Duration(milliseconds: 200);

  /// A keystroke keeps the window on [interactiveInterval] this long.
  static const interactiveHoldMs = 1500;

  /// The delay before the next flush, for pending output that arrived at
  /// [nowMs], when the last flush ran at [lastFlushMs] and the operator last
  /// pressed a key at [lastUserInputMs] (all epoch milliseconds).
  static Duration nextDelay({
    required int nowMs,
    required int lastFlushMs,
    required int lastUserInputMs,
  }) {
    final interactive = nowMs - lastUserInputMs <= interactiveHoldMs;
    final interval =
        interactive ? interactiveInterval : unattendedInterval;
    final due = lastFlushMs + interval.inMilliseconds - nowMs;
    final floor = quietDelay.inMilliseconds;
    return Duration(milliseconds: due > floor ? due : floor);
  }
}
