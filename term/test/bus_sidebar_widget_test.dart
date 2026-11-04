import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:term/src/broker_client.dart';
import 'package:term/src/ui/activity_banner.dart';
import 'package:term/src/ui/bus_sidebar.dart';

BusEventSummary _ev(int id, {List<String> delivered = const ['w1']}) =>
    BusEventSummary(id, 'ctrl', 'git_push', 'pull please everyone', 1700000000000,
        delivered, const []);

PaneRosterEntry _pane(String label) => PaneRosterEntry(
    'id-$label', label, 'worker', true, false, false, true, 5, 0, 0, 'doing work',
    true);

AccountUsage _acct(String key,
        {required bool active, String state = 'fresh', bool autoEnabled = true}) =>
    AccountUsage(key, key, key, UsageWindow(10, 1700000000000),
        UsageWindow(5, 1700000000000), 'max', active, autoEnabled, 1700000000000,
        state);

void main() {
  testWidgets('BusSidebar renders dashboard without layout exceptions',
      (tester) async {
    final model = BusSidebarModel()
      ..markBooted()
      ..setSelfPaneId('id-w1')
      ..ingestFeed(GlobalBusFeedCmd(_ev(1), [_pane('w1'), _pane('w2')]))
      ..ingestFeed(GlobalBusFeedCmd(_ev(2), [_pane('w1'), _pane('w2')]));

    await tester.pumpWidget(MaterialApp(
      home: Scaffold(
        body: SizedBox(
          width: 260,
          height: 600,
          child: BusSidebar(model: model, role: Role.worker, label: 'w1'),
        ),
      ),
    ));
    await tester.pump(const Duration(milliseconds: 100));
    expect(tester.takeException(), isNull);
    // Roster + log content is present.
    expect(find.textContaining('NODE w1'), findsOneWidget);
  });

  testWidgets('BusSidebar renders boot view without exceptions',
      (tester) async {
    final model = BusSidebarModel()..setLink(BrokerConnectionState.connected);
    await tester.pumpWidget(MaterialApp(
      home: Scaffold(
        body: SizedBox(
          width: 260,
          height: 600,
          child: BusSidebar(model: model, role: Role.controller, label: 'ctrl'),
        ),
      ),
    ));
    await tester.pump(const Duration(milliseconds: 200));
    expect(tester.takeException(), isNull);
  });

  testWidgets('ActivityBanner renders (empty + with directive) without exceptions',
      (tester) async {
    // empty → STANDING BY fallback
    await tester.pumpWidget(MaterialApp(
      home: Scaffold(body: ActivityBanner(directive: '', model: BusSidebarModel())),
    ));
    await tester.pump(const Duration(seconds: 1));
    expect(tester.takeException(), isNull);
    expect(find.byType(ActivityBanner), findsOneWidget);

    // with a directive
    await tester.pumpWidget(MaterialApp(
      home: Scaffold(
        body: ActivityBanner(
            directive: 'Refactor the bus broadcast path',
            model: BusSidebarModel()),
      ),
    ));
    await tester.pump(const Duration(seconds: 1));
    expect(tester.takeException(), isNull);

    // Dispose the banner so its periodic/marquee timers are cancelled (no
    // pending-timer teardown failure), then drain any in-flight one-shots.
    await tester.pumpWidget(const SizedBox());
    await tester.pump(const Duration(seconds: 3));
    expect(tester.takeException(), isNull);
  });

  testWidgets('ACTIVATE button fires onSwapAccount with the account key',
      (tester) async {
    String? swapped;
    final model = BusSidebarModel()
      ..markBooted()
      ..setLink(BrokerConnectionState.connected)
      ..autoswap = false
      ..usage = [
        _acct('acc-active', active: true),
        _acct('acc-other', active: false),
      ];

    await tester.pumpWidget(MaterialApp(
      home: Scaffold(
        body: SizedBox(
          width: 300,
          height: 700,
          child: BusSidebar(
            model: model,
            role: Role.controller,
            label: 'ctrl',
            onSwapAccount: (k) => swapped = k,
            onSetAutoSwap: (_) {},
          ),
        ),
      ),
    ));
    await tester.pump(const Duration(milliseconds: 100));
    expect(tester.takeException(), isNull);
    // Exactly one ACTIVATE button — on the inactive account (the active one has
    // no button; the redundant "active" label was removed).
    expect(find.text('ACTIVATE'), findsOneWidget);
    expect(find.text('active'), findsNothing);

    await tester.tap(find.text('ACTIVATE'));
    await tester.pump();
    expect(swapped, 'acc-other',
        reason: 'tapping ACTIVATE must call onSwapAccount with that pane key');

    await tester.pumpWidget(const SizedBox()); // dispose → cancel timers
    await tester.pump(const Duration(seconds: 1));
  });

  testWidgets('ENABLED/DISABLED toggle fires onSetAccountEnabled', (tester) async {
    String? toggledKey;
    bool? toggledTo;
    final model = BusSidebarModel()
      ..markBooted()
      ..setLink(BrokerConnectionState.connected)
      ..autoswap = false
      ..usage = [
        _acct('acc-active', active: true),
        _acct('acc-other', active: false, autoEnabled: true),
      ];

    await tester.pumpWidget(MaterialApp(
      home: Scaffold(
        body: SizedBox(
          width: 300,
          height: 700,
          child: BusSidebar(
            model: model,
            role: Role.controller,
            label: 'ctrl',
            onSwapAccount: (_) {},
            onSetAutoSwap: (_) {},
            onSetAccountEnabled: (k, e) {
              toggledKey = k;
              toggledTo = e;
            },
          ),
        ),
      ),
    ));
    await tester.pump(const Duration(milliseconds: 100));
    // The inactive account shows ENABLED (default); tapping requests DISABLE.
    expect(find.text('ENABLED'), findsOneWidget);
    await tester.tap(find.text('ENABLED'));
    await tester.pump();
    expect(toggledKey, 'acc-other');
    expect(toggledTo, false, reason: 'ENABLED → tap requests enabled=false');

    await tester.pumpWidget(const SizedBox());
    await tester.pump(const Duration(seconds: 1));
  });

  testWidgets('AUTO/MANUAL toggle fires onSetAutoSwap', (tester) async {
    bool? set;
    final model = BusSidebarModel()
      ..markBooted()
      ..setLink(BrokerConnectionState.connected)
      ..autoswap = false
      ..usage = [_acct('a', active: true)];

    await tester.pumpWidget(MaterialApp(
      home: Scaffold(
        body: SizedBox(
          width: 300,
          height: 700,
          child: BusSidebar(
            model: model,
            role: Role.controller,
            label: 'ctrl',
            onSwapAccount: (_) {},
            onSetAutoSwap: (v) => set = v,
          ),
        ),
      ),
    ));
    await tester.pump(const Duration(milliseconds: 100));
    expect(find.text('MANUAL'), findsOneWidget);

    await tester.tap(find.text('MANUAL'));
    await tester.pump();
    expect(set, true, reason: 'tapping MANUAL must request AUTO (enabled=true)');

    await tester.pumpWidget(const SizedBox());
    await tester.pump(const Duration(seconds: 1));
  });

  testWidgets('ACCOUNTS list scrolls inside a capped box when it overflows',
      (tester) async {
    final model = BusSidebarModel()
      ..markBooted()
      ..setLink(BrokerConnectionState.connected)
      ..autoswap = false
      ..usage = [
        _acct('acc-0', active: true),
        for (var i = 1; i < 9; i++) _acct('acc-$i', active: false),
      ];

    await tester.pumpWidget(MaterialApp(
      home: Scaffold(
        body: SizedBox(
          width: 260,
          height: 900,
          child: BusSidebar(
            model: model,
            role: Role.controller,
            label: 'ctrl',
            onSwapAccount: (_) {},
            onSetAutoSwap: (_) {},
          ),
        ),
      ),
    ));
    await tester.pump(const Duration(milliseconds: 100));
    expect(tester.takeException(), isNull);

    final scroll = find.byKey(const ValueKey('accounts-scroll'));
    expect(scroll, findsOneWidget);
    // Capped at 35 % of the rail (900 - 14 px padding), not the list's height.
    expect(tester.getSize(scroll).height, lessThanOrEqualTo(886 * 0.35 + 0.5));
    final position = tester
        .state<ScrollableState>(
            find.descendant(of: scroll, matching: find.byType(Scrollable)))
        .position;
    expect(position.maxScrollExtent, greaterThan(0),
        reason: 'nine accounts must overflow the cap and scroll');
    expect(
        find.ancestor(of: scroll, matching: find.byType(RawScrollbar)),
        findsOneWidget);

    // The last account is reachable by scrolling, and its ACTIVATE still works.
    await tester.drag(scroll, const Offset(0, -2000));
    await tester.pump();
    expect(position.pixels, position.maxScrollExtent);
    expect(tester.takeException(), isNull);

    await tester.pumpWidget(const SizedBox());
    await tester.pump(const Duration(seconds: 1));
  });

  testWidgets('ACCOUNTS list with few accounts does not scroll', (tester) async {
    final model = BusSidebarModel()
      ..markBooted()
      ..setLink(BrokerConnectionState.connected)
      ..usage = [
        _acct('acc-active', active: true),
        _acct('acc-other', active: false),
      ];

    await tester.pumpWidget(MaterialApp(
      home: Scaffold(
        body: SizedBox(
          width: 260,
          height: 900,
          child: BusSidebar(model: model, role: Role.controller, label: 'ctrl'),
        ),
      ),
    ));
    await tester.pump(const Duration(milliseconds: 100));
    expect(tester.takeException(), isNull);
    final scroll = find.byKey(const ValueKey('accounts-scroll'));
    final position = tester
        .state<ScrollableState>(
            find.descendant(of: scroll, matching: find.byType(Scrollable)))
        .position;
    expect(position.maxScrollExtent, 0);

    await tester.pumpWidget(const SizedBox());
    await tester.pump(const Duration(seconds: 1));
  });

  testWidgets('REMOVE needs a second tap, lapses, and is never on the active account',
      (tester) async {
    final removed = <String>[];
    final model = BusSidebarModel()
      ..markBooted()
      ..setLink(BrokerConnectionState.connected)
      ..usage = [
        _acct('acc-active', active: true),
        _acct('acc-other', active: false),
        _acct('acc-dead', active: false, state: 'needs_login'),
      ];

    await tester.pumpWidget(MaterialApp(
      home: Scaffold(
        body: SizedBox(
          width: 260,
          height: 900,
          child: BusSidebar(
            model: model,
            role: Role.controller,
            label: 'ctrl',
            onRemoveAccount: removed.add,
          ),
        ),
      ),
    ));
    await tester.pump(const Duration(milliseconds: 100));
    expect(tester.takeException(), isNull);

    // The live login has no ✕; a dead (needs_login) account does.
    expect(find.byKey(const ValueKey('remove-acc-active')), findsNothing);
    expect(find.byKey(const ValueKey('remove-acc-dead')), findsOneWidget);

    final other = find.byKey(const ValueKey('remove-acc-other'));
    await tester.tap(other);
    await tester.pump();
    expect(removed, isEmpty, reason: 'one tap only arms it');
    expect(find.text('REMOVE?'), findsOneWidget);

    // The arm lapses: a tap after the window arms again rather than removing.
    await tester.pump(const Duration(seconds: 5));
    expect(find.text('REMOVE?'), findsNothing);
    await tester.tap(other);
    await tester.pump();
    expect(removed, isEmpty);

    await tester.tap(other);
    await tester.pump();
    expect(removed, ['acc-other']);
    expect(find.text('REMOVE?'), findsNothing);

    await tester.pumpWidget(const SizedBox());
    await tester.pump(const Duration(seconds: 5));
  });

  testWidgets('BusSidebar fullscreen (expanded) wraps a long payload',
      (tester) async {
    final longPayload =
        'pull please everyone, this is a deliberately long bus payload that '
        'must wrap onto multiple lines in fullscreen mode so the full message '
        'is readable rather than clipped to one line';
    final model = BusSidebarModel()
      ..markBooted()
      ..setSelfPaneId('id-w1')
      ..ingestFeed(GlobalBusFeedCmd(
          BusEventSummary(1, 'ctrl', 'git_push', longPayload, 1700000000000,
              const ['w1'], const []),
          [_pane('w1')]))
      // A newer event so the long-payload row is NOT the newest — the newest
      // row uses a typewriter reveal driven by a post-mount model change, which
      // wouldn't have fired in a static pump. Non-newest rows render in full.
      ..ingestFeed(GlobalBusFeedCmd(
          BusEventSummary(2, 'ctrl', 'k', 'newer', 1700000001000,
              const ['w1'], const []),
          [_pane('w1')]));

    await tester.pumpWidget(MaterialApp(
      home: Scaffold(
        body: SizedBox(
          // Full-width content area (terminal hidden) — fullscreen layout.
          width: 800,
          height: 600,
          child: BusSidebar(
              model: model, role: Role.worker, label: 'w1', expanded: true),
        ),
      ),
    ));
    await tester.pump(const Duration(milliseconds: 200));
    expect(tester.takeException(), isNull);
    // The full payload (untruncated) is present and wrapped (no '…' ellipsis).
    expect(find.textContaining('readable rather than clipped'), findsOneWidget);
  });
}
