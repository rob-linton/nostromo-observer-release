// Regression guard: the term must NOT auto-scroll a scrolled-up view to the
// bottom while new output arrives — it must tail-follow only when the view is
// already at the bottom.
//
// DIRECTIVE #2 finding: the operator initially reported "auto-scrolls to the
// bottom every ~1s". Measuring xterm 4.0.0 directly (this test) showed that its
// native RenderTerminal._stickToBottom ALREADY implements the correct
// tail-follow: a scrolled-up view holds its pixel offset across writes in BOTH
// regimes — buffer growing (maxScrollExtent increases) and buffer saturated
// (oldest line dropped, maxScrollExtent constant). So scroll-follow needed NO
// fix; the real bug was the hold shortcut (see hold_key_test.dart). This test
// pins that behaviour so a future change (e.g. re-adding a manual
// jumpTo(maxScrollExtent) in _flushPendingWrite) can't silently regress it.
import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:xterm/xterm.dart';

Future<void> _pump(WidgetTester t) async {
  await t.pump();
  await t.pump(const Duration(milliseconds: 16));
}

void main() {
  testWidgets('a scrolled-up view holds across writes; at-bottom keeps following',
      (t) async {
    final term = Terminal(maxLines: 40); // small max → saturates quickly
    final sc = ScrollController();
    await t.pumpWidget(MaterialApp(
      home: Scaffold(
        body: SizedBox(
          width: 600,
          height: 200,
          child: TerminalView(term, scrollController: sc),
        ),
      ),
    ));
    await _pump(t);

    double px() => sc.position.pixels;
    double maxx() => sc.position.maxScrollExtent;

    // ---- Regime A: below maxLines (maxScrollExtent grows per line) ----------
    for (var i = 0; i < 30; i++) {
      term.write('A-$i\r\n');
      await _pump(t);
    }
    expect(maxx(), greaterThan(0), reason: 'scrollback must exist to test');
    sc.jumpTo(maxx() / 2); // operator scrolls up to read history
    await _pump(t);
    final aBefore = px();
    for (var i = 0; i < 5; i++) {
      term.write('A-more-$i\r\n');
      await _pump(t);
    }
    expect(px(), aBefore,
        reason: 'GROWING buffer: a scrolled-up view must not move while output arrives');

    // ---- Regime B: saturated (oldest dropped, maxScrollExtent constant) -----
    for (var i = 0; i < 80; i++) {
      term.write('B-$i\r\n');
      await _pump(t);
    }
    sc.jumpTo(maxx() / 2);
    await _pump(t);
    final bBefore = px();
    for (var i = 0; i < 10; i++) {
      term.write('B-more-$i\r\n');
      await _pump(t);
    }
    expect(px(), bBefore,
        reason: 'SATURATED buffer: a scrolled-up view must still not move (the '
            'operator-reported "yank to bottom" must NOT happen)');

    // ---- Follow resumes at the bottom --------------------------------------
    sc.jumpTo(maxx());
    await _pump(t);
    for (var i = 0; i < 5; i++) {
      term.write('C-$i\r\n');
      await _pump(t);
    }
    expect((maxx() - px()).abs(), lessThan(1),
        reason: 'at the bottom, tail-follow must keep the view pinned to bottom');
  });
}
