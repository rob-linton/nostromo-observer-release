/// NOSTROMO-LINK — a retro-CRT phosphor "mission control" sidebar that renders
/// fleet-wide bus telemetry (the broker's `GlobalBusFeed`) to the right of the
/// terminal. Pure Flutter — `ChangeNotifier` + `CustomPainter` + animation
/// controllers, no new packages.
library;

import 'dart:async';

import 'package:flutter/material.dart';

import '../broker_client.dart';
import '../docking.dart';
import 'docking_panel.dart';
import 'mono_font.dart';
import 'nostromo_art.dart';
import 'theme/nostromo_tokens.dart';

/// Docked NOSTROMO-LINK rail width. Widened 260 → 312 (+20%, operator directive
/// 2026-09-04) to give the emblem, rules, TRAFFIC LOG, ROSTER and ACCOUNTS panel
/// more room. The internal widgets are width-adaptive — the frames/rules/emblem
/// via LayoutBuilder+`_frameInner`, the roster pills via `Expanded`, the log/
/// roster columns via `CrossAxisAlignment.stretch` — so they consume the extra
/// width without per-widget sizing. The fullscreen overlay ignores this (it spans
/// the whole area).
const double kSidebarDockedWidth = 312;

/// ROSTER worker-name column widths — widened for the 312px rail (operator
/// 2026-09-04; were clip 16 / pad 13 on the old 260px rail). `pad` right-pads a
/// short name so the RDY/ack columns line up; `clip` truncates a long one.
const int _kRosterNameClip = 24;
const int _kRosterNamePad = 20;

// ---- phosphor palette — sourced from the active skin's NostromoTokens -------
// PR-1 (OP-4): these read the token seam instead of hardcoded hexes. The `crt`
// skin carries today's exact values, so rendering is byte-identical. A future
// picker flips `nostromoTokens` in one place and re-themes the whole sidebar.
// See ui/theme/nostromo_tokens.dart.
NostromoTokens get _tk => nostromoTokens;
Color get _bg => _tk.ground;
Color get _bright => _tk.accent1;
Color get _base => _tk.text;
Color get _dim => _tk.textDim;
Color get _amber => _tk.warn;
Color get _ackFlash => _tk.accent2;
Color get _red => _tk.crit;

/// One row in the TRAFFIC LOG. Identity is the **target** pane(s) — every bus
/// event is controller-published, so `from` is ~always the controller.
class BusLogRow {
  final int id;
  final String target;
  final String kind;
  final String payload; // already sanitized
  final int tsMs;
  final List<String> queuedTargets;
  String tag; // 'OK' | 'QUEUED' | 'ACK'
  bool flash;
  BusLogRow({
    required this.id,
    required this.target,
    required this.kind,
    required this.payload,
    required this.tsMs,
    required this.queuedTargets,
    required this.tag,
    this.flash = false,
  });
}

/// Sidebar state. Persists `log`/`roster`/`booted` across WS reconnects (the
/// stream survives; we never clear on offline→reconnected).
class BusSidebarModel extends ChangeNotifier {
  static const int _logCap = 14;

  final List<BusLogRow> log = [];
  List<PaneRosterEntry> roster = const [];
  /// Configured fleet slots (controller only; polled from GET /slots). Empty
  /// slots render greyed so the full capacity is always visible.
  List<SlotInfo> slots = const [];
  /// Whether the operator has confirmed a manual slot-spawn at least once this
  /// session — the confirm dialog is shown only on the FIRST greyed-slot click.
  bool manualSpawnConfirmed = false;
  BrokerConnectionState link = BrokerConnectionState.offline;
  bool booted = false;
  String? selfPaneId;

  /// Per-account Max usage for the ACCOUNTS panel (controller window only) and
  /// the current failover-toggle state. Fed by `UsageFeedCmd`.
  List<AccountUsage> usage = const [];
  bool autoswap = false;

  /// This pane's label + whether to show fleet-wide traffic. The controller
  /// sees EVERY event (`fleetView = true`); a worker's TRAFFIC LOG shows only
  /// events targeting itself. (The ROSTER is always fleet-wide regardless.)
  /// Defaults to fleet view — fail OPEN (show events) until a worker opts into
  /// filtering via configureView, so nothing is silently hidden.
  String selfLabel = '';
  bool fleetView = true;

  void configureView({required String label, required bool fleet}) {
    selfLabel = label;
    fleetView = fleet;
  }

  /// Monotonic counter bumped on each new event — the widget watches it to
  /// trigger the typewriter reveal of the newest row.
  int eventSeq = 0;

  /// Whether this window is currently shown. A hidden window (a B5 fleet worker
  /// ordered out) skips sidebar rebuilds and the clock tick entirely, and
  /// catches up in one rebuild when it is shown again.
  bool windowVisible = true;

  void setWindowVisible(bool v) {
    if (v == windowVisible) return;
    windowVisible = v;
    notifyListeners();
  }

  /// Signature of everything the roster/uplink rows DISPLAY. The broker pushes a
  /// roster-only feed every ~3 s even when nothing changed; comparing this lets
  /// [ingestFeed] skip the rebuild (a full-sidebar repaint of blurred glow text)
  /// when the visible output would be identical.
  String _rosterSig = '';

  /// The ROSTER row's idle label — seconds under 90 s, whole minutes above.
  /// Shared by the row renderer and [_rosterSig] so the signature changes
  /// exactly when the displayed text does.
  static String idleLabel(int secs) =>
      secs > 90 ? '${(secs / 60).floor()}m' : '${secs}s';

  String _computeRosterSig() {
    final b = StringBuffer()..write(eventsPerHour());
    for (final e in roster) {
      b.write('|${e.paneId},${e.label},${e.role},${e.ready},${e.paused},'
          '${e.userActive},${e.connected},${e.visible},${e.lastBusAckId},'
          '${e.busQueueLen},${idleLabel(e.idleForSecs)},${e.state},${e.topic}');
    }
    return b.toString();
  }

  /// Ids whose own-event arrived before the GlobalBusFeed row existed — the
  /// flash is applied when the row is appended (BusEvent is delivered to the
  /// target before the fleet broadcast, so the row may not exist yet).
  final Set<int> _pendingFlash = {};
  final Map<int, Timer> _flashTimers = {};

  /// Receive-times (epoch ms) of events shown to THIS pane, for the UPLINK
  /// throughput meter. Pruned to a rolling 60-minute window so it stays small.
  final List<int> _eventTimes = [];

  /// Events shown to this pane in the last 60 min == the events/hour rate.
  int eventsPerHour() {
    final cut = DateTime.now().millisecondsSinceEpoch - 3600000;
    _eventTimes.removeWhere((t) => t < cut);
    return _eventTimes.length;
  }

  void setSelfPaneId(String? id) {
    selfPaneId = id;
  }

  void setLink(BrokerConnectionState s) {
    if (s == link) return;
    link = s;
    notifyListeners();
  }

  /// Update the configured fleet slots (controller poll of GET /slots). Cheap
  /// equality check so a steady 0-change poll doesn't re-render.
  void setSlots(List<SlotInfo> s) {
    if (s.length == slots.length) {
      var same = true;
      for (var i = 0; i < s.length; i++) {
        if (s[i].cwd != slots[i].cwd ||
            s[i].filled != slots[i].filled ||
            s[i].label != slots[i].label) {
          same = false;
          break;
        }
      }
      if (same) return;
    }
    slots = s;
    notifyListeners();
  }

  void markBooted() {
    booted = true;
  }

  void ingestFeed(GlobalBusFeedCmd feed) {
    roster = feed.roster;
    final ev = feed.event;
    var changed = false;
    // Dedup against the CURRENT log (not an unbounded seen-set): bounds memory
    // AND survives a broker restart, which resets the broker's monotonic id back
    // to 1 — an old seen-set would wrongly drop those fresh post-restart events.
    final targetSet = ev == null ? const <String>{} : {...ev.delivered, ...ev.queued};
    final forMe = fleetView || targetSet.contains(selfLabel);
    if (ev != null && forMe && !log.any((r) => r.id == ev.id)) {
      final targets = targetSet.toList();
      final row = BusLogRow(
        id: ev.id,
        target: targets.isEmpty ? ev.from : targets.join('/'),
        kind: ev.kind,
        payload: sanitize(ev.payload),
        tsMs: ev.tsMs,
        queuedTargets: ev.queued,
        tag: ev.queued.isEmpty ? 'OK' : 'QUEUED',
      );
      log.add(row);
      while (log.length > _logCap) {
        // Cancel + drop the evicted row's flash timer so _flashTimers stays
        // bounded to the live log (it was leaking one entry per flashed event).
        final evicted = log.removeAt(0);
        _flashTimers.remove(evicted.id)?.cancel();
      }
      // An own-event for this id may have arrived first — apply its flash now.
      if (_pendingFlash.remove(ev.id)) _flashRow(row);
      _eventTimes.add(DateTime.now().millisecondsSinceEpoch);
      eventSeq++;
      changed = true;
    }
    if (_recomputeTags()) changed = true;
    final sig = _computeRosterSig();
    if (sig != _rosterSig) {
      _rosterSig = sig;
      changed = true;
    }
    if (changed) notifyListeners();
  }

  /// Ingest a per-account usage snapshot (controller ACCOUNTS panel). Display
  /// only — nothing is written to the pty.
  void ingestUsage(UsageFeedCmd feed) {
    usage = feed.accounts;
    autoswap = feed.autoswap;
    notifyListeners();
  }

  /// This pane received its own targeted bus event → flash its row's tag. The
  /// BusEvent is delivered to the target BEFORE the fleet broadcast, so the row
  /// may not exist yet; if so, remember the id and flash on append.
  void ingestOwnEvent(BusEventCmd ev) {
    final row = _rowFor(ev.id);
    if (row != null) {
      _flashRow(row);
    } else {
      _pendingFlash.add(ev.id);
      // Bound it: if the matching feed never arrives (dropped frame / restart),
      // drop the oldest so this can't grow without limit.
      while (_pendingFlash.length > 64) {
        _pendingFlash.remove(_pendingFlash.first);
      }
    }
    notifyListeners();
  }

  BusLogRow? _rowFor(int id) {
    for (final row in log) {
      if (row.id == id) return row;
    }
    return null;
  }

  void _flashRow(BusLogRow row) {
    row.tag = 'ACK';
    row.flash = true;
    _flashTimers[row.id]?.cancel();
    _flashTimers[row.id] = Timer(const Duration(milliseconds: 700), () {
      row.flash = false;
      row.tag = 'OK';
      _flashTimers.remove(row.id); // don't leak the fired timer entry
      notifyListeners();
    });
  }

  /// Returns true when any row's tag changed (so the caller must repaint).
  bool _recomputeTags() {
    var changed = false;
    final ackByLabel = <String, int>{};
    for (final r in roster) {
      ackByLabel[r.label] = r.lastBusAckId;
    }
    for (final row in log) {
      if (row.tag == 'QUEUED' && row.queuedTargets.isNotEmpty) {
        final allCaught =
            row.queuedTargets.every((t) => (ackByLabel[t] ?? 0) >= row.id);
        if (allCaught) {
          row.tag = 'OK';
          changed = true;
        }
      }
    }
    return changed;
  }

  /// Collapse whitespace/control chars to a single tidy line — bus payloads can
  /// be long and multi-line (e.g. the git-pull nudge). The FULL collapsed text
  /// is stored on the row so fullscreen mode can show it all; the docked
  /// (compact) view truncates at render time via [truncate].
  static String sanitize(String s, {int? max}) {
    final collapsed = s.replaceAll(RegExp(r'\s+'), ' ').trim();
    if (max != null && collapsed.length > max) {
      return '${collapsed.substring(0, max - 1)}…';
    }
    return collapsed;
  }

  /// Render-time truncation for the docked (compact) log view. Fullscreen mode
  /// shows the full (un-truncated) payload instead.
  static String truncate(String s, {int max = 80}) {
    if (s.length > max) return '${s.substring(0, max - 1)}…';
    return s;
  }

  @override
  void dispose() {
    for (final t in _flashTimers.values) {
      t.cancel();
    }
    super.dispose();
  }
}

/// The CRT instrument widget.
class BusSidebar extends StatefulWidget {
  final BusSidebarModel model;
  final Role role;
  final String label;

  /// When true the sidebar fills the whole content area (Cmd+B fullscreen): the
  /// TRAFFIC LOG wraps payloads onto multiple lines and shows the full text.
  /// When false (docked) the log rows stay compact single-line clipped.
  final bool expanded;

  /// Controller-only failover controls (ACCOUNTS panel). Null on worker panes.
  final ValueChanged<bool>? onSetAutoSwap;
  final ValueChanged<String>? onSwapAccount;

  /// Toggle an account's auto-swap eligibility: `(accountKey, enabled)`.
  final void Function(String accountKey, bool enabled)? onSetAccountEnabled;

  /// Controller-only: forget an inactive account (the ✕ on its row, confirmed
  /// by a second tap). The broker refuses the active account.
  final void Function(String accountKey)? onRemoveAccount;

  /// B5: hide/show a worker's window: `(paneId, visible)`. Controller-only.
  final void Function(String paneId, bool visible)? onSetWorkerVisible;

  /// Manually spawn a worker into an empty slot (a click on its greyed row):
  /// `(cwd)`. Controller-only.
  final void Function(String cwd)? onSpawnSlot;

  /// Open the Fleet Slots editor (add/remove allocated dirs). Controller-only.
  final VoidCallback? onConfigureSlots;

  /// DOCKING panel pairing surface (H11) — XO window only. Null until the real
  /// broker pairing is wired (S3.5): the section renders with MINT disabled.
  final DockingApi? dockingApi;

  const BusSidebar(
      {super.key,
      required this.model,
      required this.role,
      required this.label,
      this.expanded = false,
      this.onSetAutoSwap,
      this.onSwapAccount,
      this.onSetAccountEnabled,
      this.onRemoveAccount,
      this.onSetWorkerVisible,
      this.onSpawnSlot,
      this.onConfigureSlots,
      this.dockingApi});

  @override
  State<BusSidebar> createState() => _BusSidebarState();
}

class _BusSidebarState extends State<BusSidebar>
    with TickerProviderStateMixin {
  late final AnimationController _type;
  late final AnimationController _boot;
  Timer? _slowRefresh;
  int _typedSeq = -1;
  bool _bootStarted = false;
  bool _staleWhileHidden = false;
  // The ACCOUNTS list scrolls inside a capped box; the scrollbar needs the
  // same controller as the scroll view to show its thumb.
  final ScrollController _accountsScroll = ScrollController();
  // REMOVE is two taps: the first arms one account's ✕ (it turns into a red
  // REMOVE?), the second sends it. The arm lapses after a few seconds.
  String? _removeArmed;
  Timer? _removeArmTimer;

  @override
  void initState() {
    super.initState();
    _type = AnimationController(
        vsync: this, duration: const Duration(milliseconds: 600));
    _boot = AnimationController(
        vsync: this, duration: const Duration(milliseconds: 2600));
    // Low-frequency TIMERS only for the steady-state UI — NOT forever-repeating
    // AnimationControllers. A repeating controller keeps a 60fps vsync frame
    // pump alive permanently, continuously re-rasterizing the blurred phosphor
    // text on Metal — the term never idles and GPU/raster memory climbs over
    // time. Timers fire one frame each; the engine idles in between.
    //
    // The whole sidebar used to rebuild on a 600 ms cursor blink AND a 1 s
    // clock — ~3 full repaints of glow text per second in EVERY window, hidden
    // ones included. The clock + cursor now live in [_SidebarClock], a tiny
    // widget behind its own RepaintBoundary, so a tick repaints one line. The
    // only remaining whole-sidebar timer is this 30 s refresh for
    // minute-resolution text (account reset countdowns, the events/hour decay).
    _slowRefresh = Timer.periodic(const Duration(seconds: 30), (_) {
      if (mounted && widget.model.windowVisible) setState(() {});
    });
    widget.model.addListener(_onModel);
  }

  @override
  void didChangeDependencies() {
    super.didChangeDependencies();
    // MediaQuery (reduce-motion) must be read here, NOT in initState.
    _maybeBoot();
  }

  void _onModel() {
    if (!mounted) return;
    final m = widget.model;
    // A hidden window does no sidebar work; it catches up in one rebuild (no
    // typewriter replay) when it is shown again.
    if (!m.windowVisible) {
      _staleWhileHidden = true;
      return;
    }
    _maybeBoot();
    if (m.eventSeq != _typedSeq) {
      _typedSeq = m.eventSeq;
      if (_staleWhileHidden) {
        _type.value = 1.0;
      } else {
        _type.forward(from: 0);
      }
    }
    _staleWhileHidden = false;
    setState(() {});
  }

  void _maybeBoot() {
    final m = widget.model;
    final connected = m.link == BrokerConnectionState.connected ||
        m.link == BrokerConnectionState.reconnected;
    if (!_bootStarted && !m.booted && connected) {
      _bootStarted = true;
      final reduceMotion = MediaQuery.maybeOf(context)?.disableAnimations ?? false;
      if (reduceMotion) {
        _boot.value = 1.0;
        m.markBooted();
      } else {
        _boot.forward().whenComplete(m.markBooted);
      }
    }
  }

  @override
  void dispose() {
    widget.model.removeListener(_onModel);
    _slowRefresh?.cancel();
    _accountsScroll.dispose();
    _removeArmTimer?.cancel();
    _type.dispose();
    _boot.dispose();
    super.dispose();
  }

  bool get _booting => widget.model.booted == false && _boot.value < 1.0;

  @override
  Widget build(BuildContext context) {
    return RepaintBoundary(
      child: Container(
        color: _bg,
        child: Stack(
          children: [
            Padding(
              padding: const EdgeInsets.fromLTRB(8, 8, 8, 6),
              // The rail height caps the ACCOUNTS list (_accountsMaxShare).
              child: _booting
                  ? _bootView()
                  : LayoutBuilder(
                      builder: (_, box) => _dashboardView(box.maxHeight)),
            ),
            // CRT overlay (scanlines + bloom) — STATIC (painted once, cached).
            // No per-frame flicker: that would force a 60fps repaint loop.
            // PR-1 (OP-4): gated on the skin's fxScanlines flag. crt = true, so
            // this renders exactly as before; lcars/light/dark omit it.
            // Own RepaintBoundary: without it the overlay (one drawRect per
            // 3 px) was re-recorded every time anything else in the sidebar
            // repainted, despite shouldRepaint => false.
            if (_tk.fxScanlines)
              const Positioned.fill(
                child: IgnorePointer(
                  child: RepaintBoundary(
                    child: CustomPaint(painter: _CrtOverlayPainter()),
                  ),
                ),
              ),
          ],
        ),
      ),
    );
  }

  // ---- boot view -----------------------------------------------------------
  Widget _bootView() {
    return AnimatedBuilder(
      animation: _boot,
      builder: (_, _) {
        final t = _boot.value;
        // First ~40% reveals the crawl lines, then the ship draws in.
        final crawlN = (kBootCrawl.length * (t / 0.4).clamp(0.0, 1.0)).ceil();
        final shipT = ((t - 0.35) / 0.65).clamp(0.0, 1.0);
        final shipN = (kNostromoShip.length * shipT).ceil();
        return Column(
          crossAxisAlignment: CrossAxisAlignment.start,
          children: [
            for (int i = 0; i < crawlN && i < kBootCrawl.length; i++)
              _line(kBootCrawl[i],
                  color: i == kBootCrawl.length - 1 ? _bright : _base),
            const SizedBox(height: 6),
            for (int i = 0; i < shipN && i < kNostromoShip.length; i++)
              _line(kNostromoShip[i], color: _base, glow: 8),
            _line(((t * 8).floor()).isEven ? '▮' : ' ', color: _bright),
          ],
        );
      },
    );
  }

  // ---- dashboard view ------------------------------------------------------
  Widget _dashboardView(double railHeight) {
    final m = widget.model;
    // The ACCOUNTS list may take at most this share of the rail; past that it
    // scrolls, so the TRAFFIC LOG and ROSTER keep their room.
    final accountsMax = railHeight.isFinite
        ? (railHeight * _accountsMaxShare).clamp(80.0, double.infinity)
        : 240.0;
    final connected = m.link == BrokerConnectionState.connected ||
        m.link == BrokerConnectionState.reconnected;
    final roleStr = roleDisplay(widget.role);
    // stretch → children fill the full width; in fullscreen this is what makes
    // the logo, rules, traffic log and roster actually use the whole screen
    // instead of staying pinned at the 260px rail width.
    return Column(
      crossAxisAlignment: CrossAxisAlignment.stretch,
      children: [
        // WEYLAND-YUTANI emblem — body-size box filling the width (edges align
        // with the rules below).
        _logo(),
        _ruleW(),
        _line('NODE ${widget.label} · $roleStr', color: _base),
        _uplink(connected),
        ..._accountsSection(accountsMax),
        ..._dockingSection(),
        _ruleW(),
        _line('> TRAFFIC LOG', color: _bright, size: 10),
        Expanded(child: _logView()),
        _ruleW(),
        _line('ROSTER · ${m.roster.length} NODES', color: _bright, size: 10),
        if (widget.role == Role.controller && widget.onSetWorkerVisible != null)
          _workersControl(),
        ..._rosterRows(),
        _ruleW(),
        _line(kWeylandYutani,
            color: _dim, size: 8, glow: 0),
        Row(children: [
          Expanded(
            child: _line(connected ? 'LINK ● ONLINE' : 'LINK ○ OFFLINE',
                color: connected ? _bright : _red),
          ),
          _SidebarClock(model: widget.model, style: _style(color: _base)),
        ]),
      ],
    );
  }

  Widget _uplink(bool connected) {
    // BUS throughput: events/hour shown to this pane (fleet-wide on the
    // controller) over a rolling 60-minute window. The bar is FULL at 10 events
    // (one filled cell per event), plus the raw rate.
    final rate = widget.model.eventsPerHour();
    const cells = 10;
    const full = 10; // events/hour that fills the bar (one cell per event)
    final on = ((rate / full).clamp(0.0, 1.0) * cells).round();
    final bar = '█' * on + '░' * (cells - on);
    return _line('BUS $bar ${rate.toString().padLeft(2)}/h',
        color: connected ? _base : _red);
  }

  // ---- ACCOUNTS / USAGE panel (controller window only) ---------------------

  /// Utilization threshold at which a swap is suggested. Display-only — the
  /// broker owns the authoritative trigger (usage_config.swap_threshold_pct).
  static const double _swapThreshold = 90.0;

  /// Most of the rail's height the ACCOUNTS list may use before it scrolls.
  static const double _accountsMaxShare = 0.35;

  List<Widget> _accountsSection(double maxListHeight) {
    final m = widget.model;
    // Controller-only, and only once we have data. Workers never see it.
    if (widget.role != Role.controller || m.usage.isEmpty) return const [];

    AccountUsage? active;
    for (final a in m.usage) {
      if (a.isActive) active = a;
    }
    final activeUtil = active == null ? 0.0 : _maxUtil(active);
    final suggest = activeUtil >= _swapThreshold;

    final rows = <Widget>[
      _ruleW(),
      Row(
        children: [
          Expanded(child: _line('> ACCOUNTS', color: _bright, size: 10)),
          // Same pill style + width as the ACTIVATE buttons. Color-coded so the
          // current failover mode is obvious: green = MANUAL (safe default),
          // amber = AUTO (armed — will swap on its own).
          _pillButton(
            label: m.autoswap ? 'AUTO' : 'MANUAL',
            color: m.autoswap ? _amber : _base,
            onTap: () => widget.onSetAutoSwap?.call(!m.autoswap),
          ),
        ],
      ),
    ];
    if (suggest && !m.autoswap) {
      rows.add(_line(
          '  ! active ${activeUtil.toStringAsFixed(0)}% — tap ACTIVATE below',
          color: _red,
          size: 10));
    }
    final list = <Widget>[];
    for (var i = 0; i < m.usage.length; i++) {
      // A dotted rule BETWEEN accounts — not above the first (the ACCOUNTS
      // header sits there) and not after the last (a rule already precedes the
      // TRAFFIC LOG section below).
      if (i > 0) list.add(_ruleW());
      list.add(_accountRow(m.usage[i]));
    }
    rows.add(_accountsList(list, maxListHeight));
    return rows;
  }

  /// The account rows scroll inside a box capped at [maxHeight]. Uncapped, nine
  /// accounts filled the XO rail and squeezed the TRAFFIC LOG to a few lines
  /// (operator, 2026-11-04). The header, the AUTO/MANUAL toggle and the swap
  /// warning stay outside the scroll so they are always visible. The thumb is
  /// always shown while the list overflows, and absent when it fits.
  Widget _accountsList(List<Widget> rows, double maxHeight) {
    return ConstrainedBox(
      constraints: BoxConstraints(maxHeight: maxHeight),
      child: RawScrollbar(
        controller: _accountsScroll,
        thumbVisibility: true,
        thickness: 4,
        radius: Radius.zero,
        thumbColor: _base.withValues(alpha: 0.7),
        // The platform's own desktop scrollbar would draw a second thumb.
        child: ScrollConfiguration(
          behavior: ScrollConfiguration.of(context).copyWith(scrollbars: false),
          child: SingleChildScrollView(
            key: const ValueKey('accounts-scroll'),
            controller: _accountsScroll,
            primary: false,
            // Room for the thumb, so it never covers the ACTIVATE buttons.
            padding: const EdgeInsets.only(right: 8),
            child: Column(
              crossAxisAlignment: CrossAxisAlignment.stretch,
              children: rows,
            ),
          ),
        ),
      ),
    );
  }

  /// DOCKING panel (H11 / §9.7) — XO (controller) window only. Crew panes never
  /// see it. The panel itself renders read-only when [BusSidebar.dockingApi] is
  /// null (the pre-S3.5 "not wired yet" state).
  List<Widget> _dockingSection() {
    if (widget.role != Role.controller) return const [];
    return [
      _ruleW(),
      Padding(
        padding: const EdgeInsets.symmetric(horizontal: 4),
        child: DockingPanel(api: widget.dockingApi),
      ),
    ];
  }

  double _maxUtil(AccountUsage a) =>
      a.fiveHour.utilization > a.sevenDay.utilization
          ? a.fiveHour.utilization
          : a.sevenDay.utilization;

  Widget _accountRow(AccountUsage a) {
    final marker = a.isActive ? '◉' : '·';
    final markerColor = a.isActive ? _bright : _dim;
    // Every account except the currently-active one (and dead-token ones that
    // need a re-login) gets ENABLED/DISABLED + ACTIVATE buttons.
    final canActivate = !a.isActive && a.state != 'needs_login';
    // Minimal top padding — the dotted rule between accounts (added in
    // _accountsSection) provides the separation now.
    return Padding(
      padding: const EdgeInsets.only(top: 3),
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.stretch,
        children: [
          Row(
            children: [
              // The ◉ marker (bright) + top-of-list position already mark the
              // active account, so no separate "active" label is needed.
              _line(' $marker ', color: markerColor, size: 11),
              Expanded(
                child: _line(a.label,
                    color: a.isActive ? _bright : _base, size: 11)),
              _stateChip(a),
              // Never on the active account: that is the live login.
              if (!a.isActive && widget.onRemoveAccount != null)
                _removeButton(a),
            ],
          ),
          // Buttons on their own line, right-justified, between the email and
          // the usage bars: ENABLED/DISABLED (auto eligibility) then ACTIVATE.
          if (canActivate)
            Padding(
              padding: const EdgeInsets.symmetric(vertical: 2),
              child: Row(
                mainAxisAlignment: MainAxisAlignment.end,
                children: [
                  _enabledButton(a),
                  const SizedBox(width: 6),
                  _activateButton(a),
                ],
              ),
            ),
          _usageBar('5h', a.fiveHour),
          _usageBar('7d', a.sevenDay),
        ],
      ),
    );
  }

  /// The ✕ that forgets an account. First tap arms it (a red REMOVE? for
  /// [_removeArmWindow]); a second tap while armed sends the removal.
  static const Duration _removeArmWindow = Duration(seconds: 4);

  Widget _removeButton(AccountUsage a) {
    final armed = _removeArmed == a.accountKey;
    return MouseRegion(
      cursor: SystemMouseCursors.click,
      child: GestureDetector(
        key: ValueKey('remove-${a.accountKey}'),
        behavior: HitTestBehavior.opaque,
        onTap: () {
          _removeArmTimer?.cancel();
          if (armed) {
            setState(() => _removeArmed = null);
            widget.onRemoveAccount?.call(a.accountKey);
            return;
          }
          setState(() => _removeArmed = a.accountKey);
          _removeArmTimer = Timer(_removeArmWindow, () {
            if (mounted) setState(() => _removeArmed = null);
          });
        },
        child: Container(
          margin: const EdgeInsets.only(left: 4),
          padding: const EdgeInsets.symmetric(horizontal: 4),
          decoration: armed
              ? BoxDecoration(border: Border.all(color: _red, width: 1))
              : null,
          child: Text(armed ? 'REMOVE?' : '✕',
              style: _style(color: armed ? _red : _dim, size: armed ? 9 : 11)),
        ),
      ),
    );
  }

  /// Auto-swap eligibility toggle. DISABLED excludes this account from auto
  /// target selection; manual ACTIVATE still works either way.
  Widget _enabledButton(AccountUsage a) => _pillButton(
        label: a.autoEnabled ? 'ENABLED' : 'DISABLED',
        color: a.autoEnabled ? _base : _dim,
        onTap: () =>
            widget.onSetAccountEnabled?.call(a.accountKey, !a.autoEnabled),
      );

  Widget _activateButton(AccountUsage a) => _pillButton(
        label: 'ACTIVATE',
        color: _amber,
        onTap: () => widget.onSwapAccount?.call(a.accountKey),
      );

  /// A fixed-width, bordered, opaque-hit, cursor-changing pill button. Shared by
  /// the ACTIVATE buttons and the AUTO/MANUAL toggle so they match in width and
  /// style. The opaque hit area (not a bare GestureDetector-around-Text) makes
  /// the WHOLE box clickable — the fix for the original "not clickable" bug where
  /// default deferToChild hit-testing only registered taps on a 9px text's ink.
  Widget _pillButton({
    required String label,
    required Color color,
    required VoidCallback? onTap,
  }) {
    return MouseRegion(
      cursor: SystemMouseCursors.click,
      child: GestureDetector(
        behavior: HitTestBehavior.opaque,
        onTap: onTap,
        child: Container(
          width: 76,
          padding: const EdgeInsets.symmetric(vertical: 2),
          alignment: Alignment.center,
          decoration: BoxDecoration(border: Border.all(color: color, width: 1)),
          child: Text(label, style: _style(color: color, size: 9, glow: 4)),
        ),
      ),
    );
  }

  Widget _stateChip(AccountUsage a) {
    switch (a.state) {
      case 'needs_login':
        return _line('LOGIN?', color: _red, size: 10);
      case 'stale':
        return _line('~stale', color: _amber, size: 10);
      case 'error':
        return _line('!err', color: _red, size: 10);
      default:
        return const SizedBox.shrink();
    }
  }

  Widget _usageBar(String tag, UsageWindow w) {
    const cells = 8;
    final on = ((w.utilization / 100).clamp(0.0, 1.0) * cells).round();
    final bar = '█' * on + '░' * (cells - on);
    final color = w.utilization >= 90
        ? _red
        : (w.utilization >= 70 ? _amber : _base);
    final reset = _countdown(w.resetsAtMs);
    final pct = w.utilization.toStringAsFixed(0).padLeft(3);
    return _line('   $tag $bar $pct% $reset', color: color, size: 10);
  }

  /// Compact "time until reset" from an epoch-ms instant. Minute resolution,
  /// redrawn by the sidebar's 30 s `_slowRefresh` timer.
  String _countdown(int? ms) {
    if (ms == null) return '';
    final rem = ms - DateTime.now().millisecondsSinceEpoch;
    if (rem <= 0) return 'now';
    final mins = rem ~/ 60000;
    final d = mins ~/ 1440;
    final h = (mins % 1440) ~/ 60;
    final mm = mins % 60;
    if (d > 0) return '${d}d${h}h';
    if (h > 0) return '${h}h${mm}m';
    return '${mm}m';
  }

  Widget _logView() {
    final m = widget.model;
    if (m.log.isEmpty) {
      return _line('  ...awaiting bus traffic...', color: _dim);
    }
    final rows = m.log.reversed.toList(); // newest first
    return ListView.builder(
      padding: EdgeInsets.zero,
      itemCount: rows.length,
      itemBuilder: (_, i) {
        final r = rows[i];
        final isNewest = i == 0 && r.id == _newestId();
        return _logRow(r, isNewest);
      },
    );
  }

  int _newestId() => widget.model.log.isEmpty ? -1 : widget.model.log.last.id;

  Widget _logRow(BusLogRow r, bool newest) {
    final tagColor = switch (r.tag) {
      'QUEUED' => _amber,
      'ACK' => _ackFlash,
      _ => _base,
    };
    final expanded = widget.expanded;
    // Full collapsed payload is stored on the row; the docked view truncates
    // here at render, fullscreen shows it all (and wraps).
    final payload = expanded ? r.payload : BusSidebarModel.truncate(r.payload);
    Widget payloadLine(String p) => expanded
        ? Text('└ $p', softWrap: true, style: _style(color: _dim, size: 10))
        : _line('└ $p', color: _dim, size: 10);
    return Column(
      crossAxisAlignment: CrossAxisAlignment.start,
      children: [
        RichText(
          // In fullscreen the title line may wrap (long target lists); docked
          // stays a single clipped line.
          maxLines: expanded ? null : 1,
          overflow: TextOverflow.clip,
          softWrap: expanded,
          text: TextSpan(
            style: _style(color: newest ? _bright : _base, size: 11),
            children: [
              TextSpan(text: '${_hhmmss(r.tsMs)} '),
              // Target only matters in the controller's fleet view — on a worker
              // every row is for itself, so the prefix is just noise.
              if (widget.model.fleetView)
                TextSpan(
                    text: '→${r.target} ',
                    style: _style(color: newest ? _bright : _base, size: 11)),
              TextSpan(text: r.kind),
              const TextSpan(text: ' '),
              TextSpan(
                  text: '[${r.tag}]',
                  style: _style(color: tagColor, size: 11, glow: r.flash ? 10 : 4)),
            ],
          ),
        ),
        if (payload.isNotEmpty)
          newest
              // Typewriter reveal of the newest row's payload. Only this line
              // listens to the 600 ms controller, behind its own boundary.
              ? RepaintBoundary(
                  child: AnimatedBuilder(
                    animation: _type,
                    builder: (_, _) {
                      final n = (payload.length * _type.value).round();
                      return payloadLine(
                          payload.substring(0, n.clamp(0, payload.length)));
                    },
                  ),
                )
              : payloadLine(payload),
      ],
    );
  }

  /// B5: WORKERS n shown / m total + show-all / hide-all (controller only).
  Widget _workersControl() {
    final workers =
        widget.model.roster.where((e) => e.role == roleWire(Role.worker)).toList();
    final total = workers.length;
    final shown = workers.where((e) => e.visible).length;
    void showAll() {
      for (final e in workers) {
        if (!e.visible) widget.onSetWorkerVisible!(e.paneId, true);
      }
    }

    void hideAll() {
      for (final e in workers) {
        if (e.visible) widget.onSetWorkerVisible!(e.paneId, false);
      }
    }

    // Prefer the allocated-slot capacity for the count (empty slots included);
    // fall back to the live-worker count when no slots are configured.
    final capacity = widget.model.slots.length;
    final running = widget.model.slots.where((s) => s.filled).length;
    final countLine = capacity > 0
        ? 'CREW $running/$capacity · $shown shown'
        : 'CREW $shown/$total SHOWN';
    return Column(
      crossAxisAlignment: CrossAxisAlignment.stretch,
      children: [
        _line(countLine, color: _dim, size: 10),
        Padding(
          padding: const EdgeInsets.symmetric(vertical: 2),
          // All three controls in one row, equal width (Expanded overrides the
          // pill's fixed width so they share the rail evenly).
          child: Row(children: [
            Expanded(
              child: _pillButton(
                  label: 'SHOW ALL',
                  color: _base,
                  onTap: total == 0 ? null : showAll),
            ),
            const SizedBox(width: 6),
            Expanded(
              child: _pillButton(
                  label: 'HIDE ALL',
                  color: _dim,
                  onTap: total == 0 ? null : hideAll),
            ),
            if (widget.onConfigureSlots != null) ...[
              const SizedBox(width: 6),
              Expanded(
                child: _pillButton(
                    label: 'CONFIG',
                    color: _base,
                    onTap: widget.onConfigureSlots),
              ),
            ],
          ]),
        ),
      ],
    );
  }

  List<Widget> _rosterRows() {
    final m = widget.model;
    final rows = <Widget>[
      for (final e in m.roster)
        Builder(builder: (_) {
          final (glyph, color) = _ledFor(e);
          final isSelf = e.paneId == m.selfPaneId;
          // The idle-vs-working status pill: WORK / IDLE / ERR for a headless
          // worker, RDY for a pty/controller pane, coloured per the CRT theme.
          final (stLabel, stColor) = _statusFor(e);
          final idle = BusSidebarModel.idleLabel(e.idleForSecs);
          // B5: on the controller, tapping a worker row toggles its window
          // visibility. Show the state on BOTH sides so it's clearly clickable:
          // ◉ = shown (click to hide), ∅ = hidden (click to show).
          final canToggle = widget.role == Role.controller &&
              e.role == roleWire(Role.worker) &&
              widget.onSetWorkerVisible != null;
          final row = RichText(
            maxLines: 1,
            overflow: TextOverflow.clip,
            text: TextSpan(
              style: _style(color: isSelf ? _bright : _base, size: 11),
              children: [
                TextSpan(text: ' $glyph ', style: _style(color: color, size: 11, glow: 6)),
                TextSpan(
                    text: e.label.length > _kRosterNameClip
                        ? e.label.substring(0, _kRosterNameClip)
                        : e.label.padRight(_kRosterNamePad)),
                TextSpan(
                    text: ' ${stLabel.padRight(4)} ',
                    style: _style(color: stColor, size: 11)),
                TextSpan(text: 'ack#${e.lastBusAckId}', style: _style(color: _dim, size: 10)),
                if (e.busQueueLen > 0)
                  TextSpan(text: ' q${e.busQueueLen}', style: _style(color: _amber, size: 10)),
                TextSpan(text: ' ${idle.padLeft(3)}', style: _style(color: _dim, size: 10)),
                if (canToggle)
                  TextSpan(
                      text: e.visible ? ' ◉ hide' : ' ∅ show',
                      style: _style(
                          color: e.visible ? _dim : _amber, size: 10)),
              ],
            ),
          );
          if (!canToggle) return row;
          return MouseRegion(
            cursor: SystemMouseCursors.click,
            child: GestureDetector(
              behavior: HitTestBehavior.opaque,
              onTap: () => widget.onSetWorkerVisible!(e.paneId, !e.visible),
              child: row,
            ),
          );
        }),
    ];
    // Controller: append greyed rows for EMPTY allocated slots — a click spawns
    // a worker into that slot (confirm dialog on the first click of the session).
    if (widget.role == Role.controller && widget.onSpawnSlot != null) {
      for (final s in m.slots.where((s) => !s.filled)) {
        rows.add(_emptySlotRow(s));
      }
    }
    return rows;
  }

  /// A greyed row for an empty allocated slot — click to spawn a worker into it.
  Widget _emptySlotRow(SlotInfo s) {
    final label = s.label.isEmpty
        ? s.cwd.split('/').where((e) => e.isNotEmpty).lastOrNull ?? s.cwd
        : s.label;
    final row = RichText(
      maxLines: 1,
      overflow: TextOverflow.clip,
      text: TextSpan(
        style: _style(color: _dim, size: 11, glow: 0),
        children: [
          TextSpan(text: ' ○ ', style: _style(color: _dim, size: 11, glow: 0)),
          TextSpan(
              text: label.length > _kRosterNameClip
                  ? label.substring(0, _kRosterNameClip)
                  : label.padRight(_kRosterNamePad)),
          TextSpan(text: ' EMPTY ', style: _style(color: _dim, size: 10, glow: 0)),
          TextSpan(text: '+ start', style: _style(color: _base, size: 10, glow: 0)),
        ],
      ),
    );
    return MouseRegion(
      cursor: SystemMouseCursors.click,
      child: GestureDetector(
        behavior: HitTestBehavior.opaque,
        onTap: () => _spawnSlotTapped(s),
        child: row,
      ),
    );
  }

  Future<void> _spawnSlotTapped(SlotInfo s) async {
    final cb = widget.onSpawnSlot;
    if (cb == null) return;
    if (!widget.model.manualSpawnConfirmed) {
      final ok = await _confirmSpawnDialog(s);
      if (ok != true) return;
      widget.model.manualSpawnConfirmed = true;
    }
    cb(s.cwd);
  }

  Future<bool?> _confirmSpawnDialog(SlotInfo s) {
    final label = s.label.isEmpty ? s.cwd : s.label;
    return showDialog<bool>(
      context: context,
      builder: (ctx) => AlertDialog(
        backgroundColor: _bg,
        shape: RoundedRectangleBorder(
          side: BorderSide(color: _base),
          borderRadius: BorderRadius.circular(4),
        ),
        title: Text('START CREW', style: _style(color: _bright, size: 14, glow: 0)),
        content: Text(
          'Spawn crew in slot "$label"?\n${s.cwd}\n\n'
          'It runs claude in that directory and joins the fleet. '
          'Its window starts hidden — tap its roster row to show it. '
          "You won't be asked again this session.",
          style: _style(color: _base, size: 12, glow: 0),
        ),
        actions: [
          TextButton(
            onPressed: () => Navigator.of(ctx).pop(false),
            child: Text('CANCEL', style: _style(color: _dim, size: 12, glow: 0)),
          ),
          TextButton(
            onPressed: () => Navigator.of(ctx).pop(true),
            child: Text('START', style: _style(color: _bright, size: 12, glow: 0)),
          ),
        ],
      ),
    );
  }

  (String, Color) _ledFor(PaneRosterEntry e) {
    if (!e.connected) return ('○', _red);
    if (e.paused) return ('◍', _dim);
    if (e.role == roleWire(Role.controller)) return ('◉', _bright);
    if (e.userActive) return ('◐', _amber);
    if (e.ready) return ('●', _bright);
    return ('·', _dim);
  }

  /// The ROSTER status pill — idle vs working per node. A headless worker carries
  /// a real turn-state (`working`/`idle`/`error`); a pty / controller pane
  /// carries `ready`. Disconnect + pause override the state (a dead or held pane
  /// isn't "idle"). Colour follows the CRT phosphor palette: amber = working,
  /// green = idle/ready, red = error/off.
  (String, Color) _statusFor(PaneRosterEntry e) {
    if (!e.connected) return ('OFF', _red);
    if (e.paused) return ('PAU', _amber);
    switch (e.state) {
      case 'working':
        return ('WORK', _amber);
      case 'idle':
        return ('IDLE', _base);
      case 'error':
        return ('ERR', _red);
      default: // 'ready' | 'starting' | unknown → ready-or-connecting fallback.
        return e.ready ? ('RDY', _base) : ('...', _dim);
    }
  }

  // ---- text helpers --------------------------------------------------------

  String _hhmmss(int tsMs) {
    final d = DateTime.fromMillisecondsSinceEpoch(tsMs);
    String two(int n) => n.toString().padLeft(2, '0');
    return '${two(d.hour)}:${two(d.minute)}:${two(d.second)}';
  }

  TextStyle _style({required Color color, double size = 11, double glow = 4}) {
    return TextStyle(
      fontFamily: kMonoFontFamily,
      fontFamilyFallback: kMonoFontFallback,
      fontSize: size,
      color: color,
      height: 1.25,
      shadows: glow > 0
          ? [Shadow(color: color.withValues(alpha: 0.6), blurRadius: glow)]
          : null,
    );
  }

  Widget _line(String text,
      {required Color color, double size = 11, double glow = 4}) {
    return Text(
      text,
      maxLines: 1,
      overflow: TextOverflow.clip,
      softWrap: false,
      style: _style(color: color, size: size, glow: glow),
    );
  }

  /// Exact width (px) of one monospace glyph at the body size — measured once
  /// and cached, using the same family+fallback stack the text renders with so
  /// the measurement matches what is actually drawn (see mono_font.dart). Used to count how many monospace chars fill a given pixel width so
  /// the rules and the logo box span the rail at the SAME (body) font size with
  /// no scaling.
  double? _charW;
  double _charWidth() {
    return _charW ??= (TextPainter(
      text: const TextSpan(
          text: '0',
          style: TextStyle(
              fontFamily: kMonoFontFamily,
              fontFamilyFallback: kMonoFontFallback,
              fontSize: 11)),
      textDirection: TextDirection.ltr,
    )..layout())
        .width;
  }

  /// Interior char count for a `+--+` / `| |` frame filling [maxWidth] at the
  /// body font size. `floor(maxWidth / charW)` total chars (incl. the two
  /// corners) never overflows; subtract the 2 corners for the interior.
  int _frameInner(double maxWidth) {
    final n = (maxWidth / _charWidth()).floor() - 2;
    return n < 2 ? 2 : n;
  }

  /// Horizontal rule `+----+` filling the available width at the body font size
  /// (no scaling), so it shares the logo box's exact left/right edges.
  Widget _ruleW() {
    return Padding(
      padding: const EdgeInsets.symmetric(vertical: 3),
      child: LayoutBuilder(
        builder: (_, c) => _line('+${'-' * _frameInner(c.maxWidth)}+',
            color: _dim, glow: 0),
      ),
    );
  }

  /// NOSTROMO wordmark — big phosphor letters with a CRT scanline stripe
  /// (operator directive 2026-08-17, replacing the old winged-pillar ASCII
  /// emblem; the flashing block cursor was dropped as too distracting). Scaled
  /// to the rail width via [FittedBox]; no animation, so nothing to leak.
  Widget _logo() {
    // Own layer: 46 pt text with 14 + 30 px blur shadows is the most expensive
    // thing in the sidebar and never changes between repaints.
    return RepaintBoundary(child: _logoBody());
  }

  Widget _logoBody() {
    return Padding(
      padding: const EdgeInsets.only(top: 6, bottom: 6),
      child: FittedBox(
        fit: BoxFit.scaleDown,
        alignment: Alignment.center,
        child: Stack(
          children: [
            RichText(
              text: TextSpan(
                // Not const: `color` reads the token seam (_bright). The
                // alpha-baked wordmark glow shadows stay hardcoded (crt-only
                // decoration; the LCARS wordmark cell replaces this wholesale).
                style: TextStyle(
                  fontFamily: kMonoFontFamily,
                  fontFamilyFallback: kMonoFontFallback,
                  fontSize: 46,
                  fontWeight: FontWeight.w800,
                  letterSpacing: 7,
                  height: 1.0,
                  color: _bright,
                  // The wordmark glow followed the accent HUE via a hardcoded
                  // phosphor-green literal, so under LCARS the letters themed to
                  // orange (`_bright` = accent1) but kept a GREEN bloom. Read the
                  // accent instead: crt.accent1 == 0xFF00FF66, so withAlpha here is
                  // byte-identical to the old literals under crt, and the bloom
                  // turns orange under LCARS with the letters. (OP-4 glow holdout.)
                  shadows: [
                    Shadow(color: _bright.withAlpha(0xE6), blurRadius: 14),
                    Shadow(color: _bright.withAlpha(0x80), blurRadius: 30),
                  ],
                ),
                children: const [
                  TextSpan(text: 'NOSTROMO'),
                ],
              ),
            ),
            // CRT scanline stripe cutting across the glyphs (the segmented look).
            // PR-1 (OP-4): gated on fxScanlines (crt = true → unchanged).
            if (_tk.fxScanlines)
              Positioned.fill(
                child: IgnorePointer(
                  child: CustomPaint(
                    painter:
                        _WordmarkScanlines(gap: 7, thickness: 2, color: _bg),
                  ),
                ),
              ),
          ],
        ),
      ),
    );
  }
}

/// Horizontal scanline stripe drawn over the NOSTROMO wordmark so the phosphor
/// letters read as stacked CRT segments. Opaque [_bg] bars = the ground showing
/// through the glyphs. Static (no animation) — repainted only on relayout.
class _WordmarkScanlines extends CustomPainter {
  final double gap;
  final double thickness;
  final Color color;
  const _WordmarkScanlines(
      {required this.gap, required this.thickness, required this.color});

  @override
  void paint(Canvas canvas, Size size) {
    final p = Paint()..color = color;
    for (double y = 0; y < size.height; y += gap) {
      canvas.drawRect(Rect.fromLTWH(0, y, size.width, thickness), p);
    }
  }

  @override
  bool shouldRepaint(_WordmarkScanlines old) =>
      old.gap != gap || old.thickness != thickness || old.color != color;
}

/// Scanlines + a faint flickering wash. Cheap: a few `drawRect`s + one alpha
/// from the flicker controller. Painted (not an `Opacity` widget) so it never
/// forces an offscreen layer or dims the phosphor text.
/// The sidebar footer clock (`HH:MM:SS ▮`). Its own widget + RepaintBoundary so
/// the 1 Hz tick repaints this one line, not the whole glow-text sidebar. The
/// cursor blinks at the same 1 Hz (the old separate 600 ms blink timer cost an
/// extra full-sidebar repaint 1.7×/s). Skips the tick while the window is
/// hidden.
class _SidebarClock extends StatefulWidget {
  final BusSidebarModel model;
  final TextStyle style;
  const _SidebarClock({required this.model, required this.style});

  @override
  State<_SidebarClock> createState() => _SidebarClockState();
}

class _SidebarClockState extends State<_SidebarClock> {
  Timer? _tick;
  bool _cursorOn = true;

  @override
  void initState() {
    super.initState();
    _tick = Timer.periodic(const Duration(seconds: 1), (_) {
      if (!mounted || !widget.model.windowVisible) return;
      setState(() => _cursorOn = !_cursorOn);
    });
  }

  @override
  void dispose() {
    _tick?.cancel();
    super.dispose();
  }

  @override
  Widget build(BuildContext context) {
    final now = DateTime.now();
    String two(int n) => n.toString().padLeft(2, '0');
    return RepaintBoundary(
      child: Text(
        '${two(now.hour)}:${two(now.minute)}:${two(now.second)} '
        '${_cursorOn ? '▮' : ' '}',
        maxLines: 1,
        overflow: TextOverflow.clip,
        softWrap: false,
        style: widget.style,
      ),
    );
  }
}

class _CrtOverlayPainter extends CustomPainter {
  const _CrtOverlayPainter();

  @override
  void paint(Canvas c, Size s) {
    final line = Paint()..color = Colors.black.withValues(alpha: 0.10);
    for (double y = 0; y < s.height; y += 3) {
      c.drawRect(Rect.fromLTWH(0, y, s.width, 1), line);
    }
    // Static top phosphor bloom band (no per-frame flicker animation).
    final bloom = Paint()
      ..shader = const LinearGradient(
        begin: Alignment.topCenter,
        end: Alignment.bottomCenter,
        colors: [Color(0x1A00FF66), Color(0x0000FF66)],
      ).createShader(Rect.fromLTWH(0, 0, s.width, 40));
    c.drawRect(Rect.fromLTWH(0, 0, s.width, 40), bloom);
  }

  @override
  bool shouldRepaint(_CrtOverlayPainter o) => false;
}
