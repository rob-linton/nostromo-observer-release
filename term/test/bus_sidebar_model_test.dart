import 'package:flutter_test/flutter_test.dart';
import 'package:term/src/broker_client.dart';
import 'package:term/src/ui/bus_sidebar.dart';

GlobalBusFeedCmd feed({
  BusEventSummary? event,
  List<PaneRosterEntry> roster = const [],
}) =>
    GlobalBusFeedCmd(event, roster);

BusEventSummary ev(
  int id, {
  String kind = 'k',
  String payload = 'p',
  List<String> delivered = const [],
  List<String> queued = const [],
}) =>
    BusEventSummary(id, 'ctrl', kind, payload, 1700000000000, delivered, queued);

PaneRosterEntry pane(String label, {int ack = 0, int qlen = 0}) =>
    PaneRosterEntry('id-$label', label, 'worker', true, false, false, true, ack,
        qlen, 0, '', true);

PaneRosterEntry idlePane(String label, int idleSecs) => PaneRosterEntry(
    'id-$label', label, 'worker', true, false, false, true, 0, 0, idleSecs, '',
    true);

void main() {
  group('roster-only feeds repaint only when the DISPLAYED roster changes', () {
    test('an identical roster push does not notify', () {
      final m = BusSidebarModel();
      var n = 0;
      m.addListener(() => n++);
      m.ingestFeed(feed(roster: [pane('w1'), pane('w2')]));
      expect(n, 1);
      m.ingestFeed(feed(roster: [pane('w1'), pane('w2')]));
      m.ingestFeed(feed(roster: [pane('w1'), pane('w2')]));
      expect(n, 1, reason: 'the broker re-pushes the roster every ~3 s');
    });

    test('an idle-seconds change past 90 s only notifies when the MINUTE '
        'label changes', () {
      final m = BusSidebarModel();
      var n = 0;
      m.addListener(() => n++);
      m.ingestFeed(feed(roster: [idlePane('w1', 125)])); // "2m"
      m.ingestFeed(feed(roster: [idlePane('w1', 128)])); // still "2m"
      expect(n, 1);
      m.ingestFeed(feed(roster: [idlePane('w1', 181)])); // "3m"
      expect(n, 2);
    });

    test('under 90 s every displayed second is a change', () {
      final m = BusSidebarModel();
      var n = 0;
      m.addListener(() => n++);
      m.ingestFeed(feed(roster: [idlePane('w1', 10)]));
      m.ingestFeed(feed(roster: [idlePane('w1', 13)]));
      expect(n, 2);
    });

    test('a new event always notifies, and a QUEUED→OK flip notifies', () {
      final m = BusSidebarModel();
      var n = 0;
      m.addListener(() => n++);
      m.ingestFeed(feed(
          event: ev(7, delivered: const [], queued: ['w1']),
          roster: [pane('w1', ack: 0)]));
      expect(n, 1);
      m.ingestFeed(feed(roster: [pane('w1', ack: 0)])); // unchanged
      expect(n, 1);
      m.ingestFeed(feed(roster: [pane('w1', ack: 7)])); // catches up → OK
      expect(n, 2);
      expect(m.log.single.tag, 'OK');
    });

    test('idleLabel matches the roster row format', () {
      expect(BusSidebarModel.idleLabel(0), '0s');
      expect(BusSidebarModel.idleLabel(90), '90s');
      expect(BusSidebarModel.idleLabel(91), '1m');
      expect(BusSidebarModel.idleLabel(3600), '60m');
    });
  });

  test('setWindowVisible notifies only on a real change', () {
    final m = BusSidebarModel();
    var n = 0;
    m.addListener(() => n++);
    m.setWindowVisible(true); // already visible
    expect(n, 0);
    m.setWindowVisible(false);
    m.setWindowVisible(false);
    expect(n, 1);
    expect(m.windowVisible, isFalse);
    m.setWindowVisible(true);
    expect(n, 2);
  });

  test('log is capped and deduped by event id', () {
    final m = BusSidebarModel();
    for (var i = 1; i <= 30; i++) {
      m.ingestFeed(feed(event: ev(i, delivered: ['w1'])));
    }
    expect(m.log.length, 14); // _logCap
    // re-ingesting an already-seen id does not append a duplicate.
    final before = m.log.length;
    m.ingestFeed(feed(event: ev(30, delivered: ['w1'])));
    expect(m.log.length, before);
  });

  test('worker log is filtered to its own events; controller sees all', () {
    final worker = BusSidebarModel()
      ..configureView(label: 'w3', fleet: false);
    worker.ingestFeed(feed(event: ev(1, delivered: ['w3']))); // mine
    worker.ingestFeed(feed(event: ev(2, delivered: ['w2']))); // not mine
    worker.ingestFeed(feed(event: ev(3, delivered: ['w3', 'w4']))); // broadcast incl me
    expect(worker.log.map((r) => r.id).toList(), [1, 3]);

    final ctrl = BusSidebarModel()..configureView(label: 'ctrl', fleet: true);
    ctrl.ingestFeed(feed(event: ev(4, delivered: ['w3'])));
    ctrl.ingestFeed(feed(event: ev(5, delivered: ['w2'])));
    expect(ctrl.log.length, 2);
  });

  test('roster is replaced wholesale on each feed', () {
    final m = BusSidebarModel();
    m.ingestFeed(feed(roster: [pane('w1'), pane('w2')]));
    expect(m.roster.length, 2);
    m.ingestFeed(feed(roster: [pane('w1')]));
    expect(m.roster.length, 1);
  });

  test('QUEUED flips to OK once the target catches up in the roster', () {
    final m = BusSidebarModel();
    // event 5 queued for w1, w1 has not acked it yet.
    m.ingestFeed(feed(
      event: ev(5, queued: ['w1']),
      roster: [pane('w1', ack: 4, qlen: 1)],
    ));
    expect(m.log.single.tag, 'QUEUED');
    // roster update: w1 now acked through 5 → tag settles to OK.
    m.ingestFeed(feed(roster: [pane('w1', ack: 5, qlen: 0)]));
    expect(m.log.single.tag, 'OK');
  });

  test('payload is sanitized (newlines collapsed, truncated)', () {
    final messy = 'line one\nline two\t\tmore   spaces';
    expect(BusSidebarModel.sanitize(messy), 'line one line two more spaces');
    final long = 'x' * 200;
    final out = BusSidebarModel.sanitize(long, max: 20);
    expect(out.length, 20);
    expect(out.endsWith('…'), true);
    // No max → full collapsed text is preserved (fullscreen shows it all).
    expect(BusSidebarModel.sanitize(long).length, 200);
  });

  test('truncate is render-time only (docked compact view)', () {
    expect(BusSidebarModel.truncate('short'), 'short');
    final long = 'y' * 200;
    final out = BusSidebarModel.truncate(long, max: 20);
    expect(out.length, 20);
    expect(out.endsWith('…'), true);
    // Boundary: exactly max chars is not truncated.
    final exact = 'z' * 80;
    expect(BusSidebarModel.truncate(exact), exact);
  });

  test('full (untruncated) payload is stored on the row for fullscreen', () {
    final m = BusSidebarModel();
    final longText = 'w' * 300;
    m.ingestFeed(feed(event: ev(1, payload: longText, delivered: ['w1'])));
    // Whitespace-collapsed but NOT truncated at ingest — the docked view
    // truncates at render via truncate(); fullscreen shows the full text.
    expect(m.log.single.payload.length, 300);
  });

  test('boot latch is set once and survives reconnect semantics', () {
    final m = BusSidebarModel();
    expect(m.booted, false);
    m.markBooted();
    expect(m.booted, true);
    // a later link drop/restore does not clear the latch or the log.
    m.ingestFeed(feed(event: ev(1, delivered: ['w1'])));
    m.setLink(BrokerConnectionState.offline);
    m.setLink(BrokerConnectionState.reconnected);
    expect(m.booted, true);
    expect(m.log.length, 1);
  });

  test('own-event ingest flashes the matching row to ACK', () {
    final m = BusSidebarModel();
    m.ingestFeed(feed(event: ev(7, queued: ['w1'])));
    expect(m.log.single.tag, 'QUEUED');
    m.ingestOwnEvent(BusEventCmd(7, 'ctrl', 'k', 'p'));
    expect(m.log.single.tag, 'ACK');
    expect(m.log.single.flash, true);
  });

  test('own-event before its feed row still flashes when the row appears', () {
    final m = BusSidebarModel();
    // BusEvent is delivered to the target BEFORE the fleet GlobalBusFeed.
    m.ingestOwnEvent(BusEventCmd(9, 'ctrl', 'k', 'p'));
    expect(m.log, isEmpty);
    m.ingestFeed(feed(event: ev(9, delivered: ['w1'])));
    expect(m.log.single.tag, 'ACK');
    expect(m.log.single.flash, true);
  });

  test('dedup survives a broker id reset (no stale seen-set)', () {
    final m = BusSidebarModel();
    // Fill past the cap so old low ids age out of the log.
    for (var i = 1; i <= 20; i++) {
      m.ingestFeed(feed(event: ev(i, delivered: ['w1'])));
    }
    expect(m.log.length, 14);
    // Broker restarts → ids reset to 1. The fresh id=1 must NOT be dropped.
    m.ingestFeed(feed(event: ev(1, kind: 'after_restart', delivered: ['w1'])));
    expect(m.log.last.id, 1);
    expect(m.log.last.kind, 'after_restart');
  });
}
