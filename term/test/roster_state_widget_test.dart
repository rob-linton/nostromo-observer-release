// The ROSTER idle-vs-working indicator: a headless worker's row shows WORK
// (turn in flight) / IDLE (awaiting next) / ERR (last turn errored); a pty /
// controller row shows RDY. This proves the TERM half of the feature — the
// broker half (build_roster reflecting the sync headless_state cache) is proven
// by broker/src/bus.rs::roster_reports_headless_turn_state.
//
// Deterministic (no device / no screenshot): it inspects the roster-row span
// tree for both the LABEL and its themed COLOUR (amber=working, green=idle/ready,
// red=error), so a regression in either the wiring or the palette fails here.
import 'package:flutter/material.dart';
import 'package:flutter/rendering.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:term/src/broker_client.dart';
import 'package:term/src/ui/bus_sidebar.dart';
import 'package:term/src/ui/theme/nostromo_tokens.dart';

// A roster entry carrying an explicit turn-state (the new field under test).
PaneRosterEntry _pane(String label, String state,
        {String role = 'worker', bool ready = true}) =>
    PaneRosterEntry('id-$label', label, role, ready, false, false, true, 0, 0,
        5, '', true, state);

// Colour of the status pill span (the span whose trimmed text == [pill]) inside
// the roster-row RichText that carries [label]. Throws if either is absent.
Color _pillColor(WidgetTester tester, String label, String pill) {
  final rich = tester.widgetList<RichText>(find.byType(RichText)).firstWhere(
        (r) =>
            r.text.toPlainText().contains(label) &&
            r.text.toPlainText().contains(pill),
        orElse: () =>
            throw TestFailure('no roster row for $label carrying "$pill"'),
      );
  Color? found;
  rich.text.visitChildren((span) {
    if (span is TextSpan && (span.text ?? '').trim() == pill) {
      found = span.style?.color;
      return false; // stop
    }
    return true;
  });
  return found ??
      (throw TestFailure('no "$pill" status span in the $label roster row'));
}

void main() {
  testWidgets('ROSTER renders WORK / IDLE / ERR / RDY in themed colours',
      (tester) async {
    final tk = nostromoTokens;
    final model = BusSidebarModel()
      ..markBooted()
      ..setSelfPaneId('id-none')
      ..ingestFeed(GlobalBusFeedCmd(null, [
        _pane('w-busy', 'working'),
        _pane('w-wait', 'idle'),
        _pane('w-bad', 'error'),
        _pane('xo', 'ready', role: 'controller'),
      ]));

    await tester.pumpWidget(MaterialApp(
      home: Scaffold(
        body: SizedBox(
          width: 320,
          height: 700,
          child: BusSidebar(model: model, role: Role.controller, label: 'xo'),
        ),
      ),
    ));
    await tester.pump(const Duration(milliseconds: 100));
    expect(tester.takeException(), isNull);

    // Every state label renders. (findRichText: the roster rows are RichText.)
    expect(find.textContaining('WORK', findRichText: true), findsWidgets);
    expect(find.textContaining('IDLE', findRichText: true), findsWidgets);
    expect(find.textContaining('ERR', findRichText: true), findsWidgets);
    expect(find.textContaining('RDY', findRichText: true), findsWidgets);

    // ...each in its CRT-phosphor colour: working=amber, idle/ready=green,
    // error=red. (If the wiring silently defaulted every row to RDY, the
    // WORK/IDLE/ERR rows wouldn't exist and these lookups would throw.)
    expect(_pillColor(tester, 'w-busy', 'WORK'), tk.warn);
    expect(_pillColor(tester, 'w-wait', 'IDLE'), tk.text);
    expect(_pillColor(tester, 'w-bad', 'ERR'), tk.crit);
    expect(_pillColor(tester, 'xo', 'RDY'), tk.text);

    // Distinctness: working and error are NOT the idle/ready colour.
    expect(tk.warn == tk.text, isFalse);
    expect(tk.crit == tk.text, isFalse);

    await tester.pumpWidget(const SizedBox()); // dispose periodic timers
    await tester.pump(const Duration(seconds: 1));
  });
}
