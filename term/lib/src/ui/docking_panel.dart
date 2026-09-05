/// The DOCKING sidebar section (H11 / §9.7 states) — XO window only.
///
/// idle (MINT + list of keys & consoles) → minted/**visible** (hyphenated code
/// + QR + fingerprint phrase + 60 s countdown + COPY) → **collapsed** (phrase +
/// REVEAL) → consumed / expired / revoked. A CONTROL WINDOW control and REVOKE /
/// RENEW live on each paired console. On a mint refusal the panel shows the
/// broker's verbatim `.env` fix.
///
/// This widget consumes a [DockingApi] so it runs on [FakeDockingApi] now (the
/// S3.6 tests) and on the real broker pairing later (S3.5). When [api] is null
/// the section renders read-only with MINT disabled and a one-line note — the
/// "not wired yet" state before S3.5.
library;

import 'dart:async';

import 'package:flutter/material.dart';
import 'package:flutter/services.dart';
import 'package:qr_flutter/qr_flutter.dart';

import '../docking.dart';
import 'mono_font.dart';
import 'theme/nostromo_tokens.dart';

// Phosphor palette — sourced from the active skin's NostromoTokens (PR-1, OP-4);
// crt carries today's exact values, so this is byte-identical.
NostromoTokens get _tk => nostromoTokens;
Color get _bright => _tk.accent1;
Color get _base => _tk.text;
Color get _dim => _tk.textDim;
Color get _amber => _tk.warn;
Color get _red => _tk.crit;

enum _Phase { idle, minting, visible, collapsed, error }

class DockingPanel extends StatefulWidget {
  /// Pairing surface. Null = real broker not wired yet (S3.5): MINT disabled.
  final DockingApi? api;

  /// How long the freshly minted code stays revealed before collapsing to the
  /// fingerprint phrase (§9.7: 60 s). Tests pass a short value.
  final Duration revealDuration;

  final DockingScope defaultScope;

  /// How often to re-poll `GET /pairing` so the consoles/keys list stays live
  /// and an external (CLI) mint is detected. `Duration.zero` disables the poll
  /// (tests pass zero for determinism); the live sidebar passes ~15 s.
  final Duration refreshInterval;

  const DockingPanel({
    super.key,
    required this.api,
    this.revealDuration = const Duration(seconds: 60),
    this.defaultScope = DockingScope.control,
    this.refreshInterval = const Duration(seconds: 15),
  });

  @override
  State<DockingPanel> createState() => _DockingPanelState();
}

class _DockingPanelState extends State<DockingPanel> {
  _Phase _phase = _Phase.idle;
  DockingCode? _code;
  DockingError? _error;
  DockingList _list = const DockingList();
  bool _copied = false;
  int _secondsLeft = 0;
  late DockingScope _scope;
  Timer? _collapseTimer;
  Timer? _tick;
  Timer? _poll;

  // CLI-mint alert (H11): the broker does not tag `minted_via`, so we detect a
  // mint this panel did NOT make by diffing the enrolment-key ids against the
  // baseline (the ids present when the panel loaded) plus the ids we minted.
  final Set<String> _knownKids = {};
  bool _baselineTaken = false;
  bool _externalMint = false;

  @override
  void initState() {
    super.initState();
    _scope = widget.defaultScope;
    _refresh();
    if (widget.api != null && widget.refreshInterval > Duration.zero) {
      _poll = Timer.periodic(widget.refreshInterval, (_) => _refresh());
    }
  }

  @override
  void dispose() {
    _collapseTimer?.cancel();
    _tick?.cancel();
    _poll?.cancel();
    super.dispose();
  }

  Future<void> _refresh() async {
    final api = widget.api;
    if (api == null) return;
    try {
      final l = await api.list();
      if (!mounted) return;
      final incoming = {for (final k in l.keys) k.kid};
      var external = false;
      if (_baselineTaken) {
        // Any enrolment key we have never seen and did not mint here.
        external = incoming.difference(_knownKids).isNotEmpty;
      } else {
        _baselineTaken = true;
      }
      _knownKids.addAll(incoming);
      setState(() {
        _list = l;
        if (external) _externalMint = true;
      });
    } catch (_) {
      // A transient list failure must never blank the panel.
    }
  }

  Future<void> _mint() async {
    final api = widget.api;
    if (api == null) return;
    setState(() {
      _phase = _Phase.minting;
      _copied = false;
      _error = null;
    });
    try {
      final code =
          await api.mint(scope: _scope, validity: const Duration(minutes: 10));
      if (!mounted) return;
      // Our own mint is expected — never let it trip the CLI-mint alert.
      _knownKids.add(code.kid);
      _baselineTaken = true;
      setState(() {
        _code = code;
        _phase = _Phase.visible;
      });
      _startReveal();
      await _refresh();
    } on DockingError catch (e) {
      if (mounted) {
        setState(() {
          _error = e;
          _phase = _Phase.error;
        });
      }
    } catch (e) {
      if (mounted) {
        setState(() {
          _error = DockingError('$e');
          _phase = _Phase.error;
        });
      }
    }
  }

  void _startReveal() {
    _collapseTimer?.cancel();
    _tick?.cancel();
    _secondsLeft = widget.revealDuration.inSeconds;
    _collapseTimer = Timer(widget.revealDuration, () {
      _tick?.cancel();
      if (mounted) setState(() => _phase = _Phase.collapsed);
    });
    _tick = Timer.periodic(const Duration(seconds: 1), (t) {
      if (!mounted) {
        t.cancel();
        return;
      }
      setState(() => _secondsLeft = (_secondsLeft - 1).clamp(0, 1 << 30));
    });
  }

  void _reveal() {
    if (_code == null) return;
    setState(() => _phase = _Phase.visible);
    _startReveal();
  }

  void _copy() {
    final code = _code;
    if (code == null) return;
    Clipboard.setData(ClipboardData(text: code.code));
    setState(() => _copied = true);
  }

  Future<void> _revokeConsole(String clientId) async {
    await widget.api?.revokeConsole(clientId);
    await _refresh();
  }

  Future<void> _revokeKey(String kid) async {
    await widget.api?.revokeKey(kid);
    await _refresh();
  }

  Future<void> _renewConsole(String clientId) async {
    await widget.api?.renewConsole(clientId);
    await _refresh();
  }

  Future<void> _controlWindow(String clientId) async {
    await widget.api?.setControlWindow(clientId, const Duration(hours: 1));
    await _refresh();
  }

  // ---- rendering -----------------------------------------------------------

  TextStyle _st({Color? color, double size = 11, FontWeight? w}) =>
      TextStyle(
        color: color ?? _base,
        fontSize: size,
        fontWeight: w,
        fontFamily: kMonoFontFamily,
        fontFamilyFallback: kMonoFontFallback,
        height: 1.3,
      );

  Widget _btn(String label, VoidCallback? onTap, {Color? color, Key? key}) =>
      GestureDetector(
        key: key,
        onTap: onTap,
        child: Container(
          padding: const EdgeInsets.symmetric(horizontal: 8, vertical: 3),
          decoration: BoxDecoration(
            border: Border.all(color: onTap == null ? _dim : (color ?? _base)),
            borderRadius: BorderRadius.circular(3),
          ),
          child: Text(label,
              style: _st(color: onTap == null ? _dim : (color ?? _base), size: 10)),
        ),
      );

  @override
  Widget build(BuildContext context) {
    final api = widget.api;
    final children = <Widget>[
      Row(
        children: [
          Expanded(child: Text('> DOCKING', style: _st(color: _bright, size: 10))),
          _btn(
            _scope.label,
            api == null ? null : () => setState(() => _scope =
                _scope == DockingScope.view
                    ? DockingScope.control
                    : DockingScope.view),
            color: _scope == DockingScope.control ? _amber : _base,
            key: const ValueKey('docking-scope'),
          ),
        ],
      ),
      const SizedBox(height: 4),
    ];

    if (_externalMint) {
      children.add(Padding(
        padding: const EdgeInsets.only(bottom: 4),
        child: Text(
          '⚠ a Docking Code was minted outside this panel — verify it',
          key: const ValueKey('docking-external-mint'),
          style: _st(color: _red, size: 10),
        ),
      ));
    }

    if (api == null) {
      children.add(Text(
        'pairing unavailable — broker mint token not found',
        style: _st(color: _dim, size: 10),
      ));
    } else {
      children.add(Align(
        alignment: Alignment.centerLeft,
        child: _btn(
          _phase == _Phase.minting ? 'MINTING…' : 'MINT DOCKING CODE',
          _phase == _Phase.minting ? null : _mint,
          color: _bright,
          key: const ValueKey('docking-mint'),
        ),
      ));
      children.addAll(_stateArea());
    }

    children.addAll(_listArea());

    return Column(
      crossAxisAlignment: CrossAxisAlignment.stretch,
      children: children,
    );
  }

  List<Widget> _stateArea() {
    switch (_phase) {
      case _Phase.idle:
      case _Phase.minting:
        return const [];
      case _Phase.visible:
        final c = _code!;
        return [
          const SizedBox(height: 6),
          SelectableText(c.code,
              key: const ValueKey('docking-code'), style: _st(color: _bright, size: 12)),
          const SizedBox(height: 6),
          Container(
            color: Colors.white,
            padding: const EdgeInsets.all(4),
            child: QrImageView(
              key: const ValueKey('docking-qr'),
              data: c.code,
              version: QrVersions.auto,
              size: 120,
              backgroundColor: Colors.white,
            ),
          ),
          const SizedBox(height: 4),
          Text('phrase: ${c.fingerprintPhrase}', style: _st(color: _base, size: 10)),
          Text('scope ${c.scope.label} · hides in ${_secondsLeft}s',
              style: _st(color: _dim, size: 10)),
          const SizedBox(height: 4),
          Row(children: [
            _btn(_copied ? 'COPIED' : 'COPY', _copied ? null : _copy,
                color: _copied ? _dim : _base, key: const ValueKey('docking-copy')),
          ]),
          if (_copied)
            Text('copied — will not be shown again', style: _st(color: _amber, size: 9)),
        ];
      case _Phase.collapsed:
        final c = _code!;
        return [
          const SizedBox(height: 6),
          Text('phrase: ${c.fingerprintPhrase}',
              key: const ValueKey('docking-collapsed'), style: _st(color: _base, size: 10)),
          const SizedBox(height: 4),
          Align(
            alignment: Alignment.centerLeft,
            child: _btn('REVEAL', _reveal,
                color: _base, key: const ValueKey('docking-reveal')),
          ),
        ];
      case _Phase.error:
        final e = _error!;
        return [
          const SizedBox(height: 6),
          Text(e.message,
              key: const ValueKey('docking-error'), style: _st(color: _red, size: 10)),
          if (e.envFix != null) ...[
            const SizedBox(height: 2),
            SelectableText(e.envFix!, style: _st(color: _amber, size: 10)),
          ],
        ];
    }
  }

  List<Widget> _listArea() {
    final rows = <Widget>[];
    if (_list.keys.isNotEmpty) {
      rows.add(const SizedBox(height: 6));
      rows.add(Text('UNUSED CODES', style: _st(color: _dim, size: 9)));
      for (final k in _list.keys) {
        rows.add(Row(children: [
          Expanded(child: Text('${k.label} · ${k.scope.label}', style: _st(size: 10))),
          _btn('REVOKE', () => _revokeKey(k.kid),
              color: _red, key: ValueKey('revoke-key-${k.kid}')),
        ]));
      }
    }
    if (_list.consoles.isNotEmpty) {
      rows.add(const SizedBox(height: 6));
      rows.add(Text('PAIRED CONSOLES', style: _st(color: _dim, size: 9)));
      for (final c in _list.consoles) {
        rows.add(Row(children: [
          Expanded(
              child: Text('${c.label} · ${c.lastIp} · ${c.scope.label}',
                  style: _st(size: 10))),
          _btn('RENEW', () => _renewConsole(c.clientId),
              color: _base, key: ValueKey('renew-${c.clientId}')),
          const SizedBox(width: 4),
          _btn('WIN', () => _controlWindow(c.clientId),
              color: _amber, key: ValueKey('window-${c.clientId}')),
          const SizedBox(width: 4),
          _btn('REVOKE', () => _revokeConsole(c.clientId),
              color: _red, key: ValueKey('revoke-${c.clientId}')),
        ]));
      }
    }
    return rows;
  }
}
