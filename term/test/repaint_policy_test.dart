import 'package:flutter_test/flutter_test.dart';
import 'package:term/src/repaint_policy.dart';

// Backlog term-controller-cpu-burn: every pty flush repaints the whole term
// window, and on the GPU-less Linux box each repaint is a software raster
// costing tens of ms of CPU. Claude's spinner and agent rows redraw ~16×/s, so
// an unattended XO window must not flush at that rate.

/// Replays pty chunks arriving every [periodMs] for [durationMs] through the
/// same scheduling the term uses (one pending timer; arm it on the first chunk
/// after a flush, with [TermFlushPolicy.nextDelay]) and returns the flush times.
List<int> simulate({
  required int periodMs,
  required int durationMs,
  int Function(int nowMs)? lastInputAt,
}) {
  const start = 1000000;
  final flushes = <int>[];
  var lastFlush = 0;
  int? timerAt;
  var pending = false;
  for (var now = start; now <= start + durationMs; now++) {
    if (timerAt != null && now >= timerAt) {
      timerAt = null;
      if (pending) {
        pending = false;
        lastFlush = now;
        flushes.add(now);
      }
    }
    if ((now - start) % periodMs == 0) {
      pending = true;
      timerAt ??= now +
          TermFlushPolicy.nextDelay(
            nowMs: now,
            lastFlushMs: lastFlush,
            lastUserInputMs: lastInputAt?.call(now) ?? 0,
          ).inMilliseconds;
    }
  }
  return flushes;
}

void main() {
  test('output after a quiet spell flushes on the next frame', () {
    final d = TermFlushPolicy.nextDelay(
        nowMs: 10000, lastFlushMs: 5000, lastUserInputMs: 0);
    expect(d, TermFlushPolicy.quietDelay);
  });

  test('unattended sustained output waits out the 200 ms interval', () {
    final d = TermFlushPolicy.nextDelay(
        nowMs: 10050, lastFlushMs: 10000, lastUserInputMs: 0);
    expect(d, const Duration(milliseconds: 150));
  });

  test('a recent keystroke switches to the ~30 fps interval', () {
    final d = TermFlushPolicy.nextDelay(
        nowMs: 10010, lastFlushMs: 10000, lastUserInputMs: 9900);
    expect(d, const Duration(milliseconds: 23));
    final later = TermFlushPolicy.nextDelay(
        nowMs: 12000, lastFlushMs: 11990, lastUserInputMs: 9900);
    expect(later, const Duration(milliseconds: 190),
        reason: 'the interactive hold lapses after 1.5 s');
  });

  test('a 16 Hz spinner repaints an unattended window at most 5 times a second',
      () {
    final f = simulate(periodMs: 60, durationMs: 10000);
    final perSec = f.length / 10;
    expect(perSec, lessThanOrEqualTo(5.1));
    expect(perSec, greaterThanOrEqualTo(4.5),
        reason: 'the spinner still moves');
    for (var i = 1; i < f.length; i++) {
      expect(f[i] - f[i - 1], greaterThanOrEqualTo(200));
    }
  });

  test('while the operator types the same output paces at ~30 fps', () {
    final f = simulate(
        periodMs: 10, durationMs: 10000, lastInputAt: (now) => now - 100);
    final perSec = f.length / 10;
    expect(perSec, lessThanOrEqualTo(30.5));
    expect(perSec, greaterThanOrEqualTo(25));
  });

  test('a lone redraw after silence is never held back', () {
    // One chunk every 2 s: each one lands 16 ms after it arrives.
    final f = simulate(periodMs: 2000, durationMs: 10100);
    expect(f.length, 6);
    for (final t in f) {
      expect((t - 1000000) % 2000, TermFlushPolicy.quietDelay.inMilliseconds);
    }
  });
}
