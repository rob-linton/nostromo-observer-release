// DIRECTIVE #2 proof for the term scroll-feel jank, and the regression guard for the fix.
//
// CONFIRMED CAUSE (ruled the named suspects out first): the prime suspect —
// AnimationController.repeat() — is already gone, and the outer-scroll double-apply is dead
// code in production (_wrapTerminalScroll is a passthrough when !_forceTallTerminal, which is
// the default under tui:default). What remains, with mechanical evidence: the NOSTROMO-LINK
// sidebar setState()s every 600ms (cursor blink) and every 1s (clock), and main.dart has NO
// RepaintBoundary — so the sidebar shares one repaint layer with the TerminalView. A repaint
// layer rasterises as a UNIT, so each sidebar tick re-rasterises the terminal too. During a
// scroll that is a periodic full-pane re-raster = the "a bit janky" hitch.
//
// This test proves that mechanism with a paint COUNTER and proves the RepaintBoundary fix:
//   * WITHOUT a RepaintBoundary, a sibling's setState repaints the "terminal" stand-in.
//   * WITH one, it does not — the terminal is isolated from the sidebar's periodic repaints.
import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';

/// A cheap stand-in for the terminal whose paints we can count.
class _PaintCounter extends StatelessWidget {
  final List<int> count; // count[0] increments on every paint
  const _PaintCounter(this.count);
  @override
  Widget build(BuildContext context) =>
      CustomPaint(size: const Size(200, 200), painter: _Counter(count));
}

class _Counter extends CustomPainter {
  final List<int> count;
  _Counter(this.count);
  @override
  void paint(Canvas canvas, Size size) => count[0]++;
  @override
  bool shouldRepaint(covariant _Counter old) => false; // only repaints if its LAYER re-rasters
}

/// A sibling that rebuilds on demand — the sidebar's 600ms/1s setState analogue.
class _Ticker extends StatefulWidget {
  const _Ticker(this.onReady);
  final void Function(VoidCallback tick) onReady;
  @override
  State<_Ticker> createState() => _TickerState();
}

class _TickerState extends State<_Ticker> {
  int _n = 0;
  @override
  void initState() {
    super.initState();
    widget.onReady(() => setState(() => _n++));
  }

  @override
  Widget build(BuildContext context) => Text('tick $_n');
}

Widget _row({required bool isolated, required List<int> count, required void Function(VoidCallback) onReady}) {
  final terminal = _PaintCounter(count);
  return MaterialApp(
    home: Scaffold(
      body: Row(
        children: [
          // the "terminal" — isolated or not
          isolated ? RepaintBoundary(child: terminal) : terminal,
          _Ticker(onReady),
        ],
      ),
    ),
  );
}

void main() {
  testWidgets('WITHOUT RepaintBoundary: a sibling setState re-rasters the terminal (the bug)',
      (tester) async {
    final count = [0];
    late VoidCallback tick;
    await tester.pumpWidget(_row(isolated: false, count: count, onReady: (t) => tick = t));
    await tester.pump();
    final base = count[0];
    tick(); // the sidebar's 600ms/1s setState analogue
    await tester.pump();
    // ignore: avoid_print
    print('UN-ISOLATED: terminal paints after a sibling setState = ${count[0] - base} '
        '(>0 means the terminal re-rasters on every sidebar tick — the jank)');
    expect(count[0], greaterThan(base));
  });

  testWidgets('WITH RepaintBoundary: a sibling setState does NOT re-raster the terminal (the fix)',
      (tester) async {
    final count = [0];
    late VoidCallback tick;
    await tester.pumpWidget(_row(isolated: true, count: count, onReady: (t) => tick = t));
    await tester.pump();
    final base = count[0];
    tick();
    await tester.pump();
    // ignore: avoid_print
    print('ISOLATED  : terminal paints after a sibling setState = ${count[0] - base} '
        '(0 means the RepaintBoundary isolates the terminal from the sidebar ticks)');
    expect(count[0], base); // no repaint of the terminal
  });
}
