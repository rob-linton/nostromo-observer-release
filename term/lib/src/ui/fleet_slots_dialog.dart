/// In-controller Fleet Slots editor — reachable anytime from a running
/// controller (⌘K · Ctrl+Shift+K, or the "slots" bar entry) so slot
/// configuration isn't a one-shot only reachable from the launch screen. Adds /
/// removes allocated worker directories via the broker's GET/PUT /slots. The
/// sidebar (which polls /slots) reflects the change within a few seconds.
library;

import 'package:file_picker/file_picker.dart';
import 'package:flutter/material.dart';
import 'package:flutter/services.dart';

import '../broker_client.dart';
import 'mono_font.dart';
import 'theme/nostromo_tokens.dart';

// Phosphor palette — sourced from the active skin's NostromoTokens (PR-1, OP-4);
// crt carries today's exact values, so this is byte-identical.
NostromoTokens get _tk => nostromoTokens;
Color get _bg => _tk.ground;
Color get _panel => _tk.panel;
Color get _bright => _tk.accent1;
Color get _base => _tk.text;
Color get _dim => _tk.textDim;

/// Show the Fleet Slots editor dialog.
Future<void> showFleetSlotsDialog(BuildContext context, BrokerClient broker) {
  return showDialog<void>(
    context: context,
    barrierColor: Colors.black.withValues(alpha: 0.72),
    builder: (_) => _FleetSlotsDialog(broker: broker),
  );
}

class _FleetSlotsDialog extends StatefulWidget {
  final BrokerClient broker;
  const _FleetSlotsDialog({required this.broker});

  @override
  State<_FleetSlotsDialog> createState() => _FleetSlotsDialogState();
}

class _FleetSlotsDialogState extends State<_FleetSlotsDialog> {
  List<SlotInfo> _slots = const [];
  bool _busy = true;

  @override
  void initState() {
    super.initState();
    _load();
  }

  Future<void> _load() async {
    final s = await widget.broker.listSlots();
    if (!mounted) return;
    setState(() {
      _slots = s;
      _busy = false;
    });
  }

  Future<void> _add() async {
    final cwd = await FilePicker.getDirectoryPath(
      dialogTitle: 'Pick a crew slot directory',
    );
    if (cwd == null || !mounted) return;
    final norm = cwd.replaceAll(RegExp(r'/+$'), '');
    if (_slots.any((s) => s.cwd == norm)) return;
    setState(() => _busy = true);
    final saved =
        await widget.broker.setSlots([..._slots, SlotInfo(cwd, '', false)]);
    if (!mounted) return;
    setState(() {
      _slots = saved;
      _busy = false;
    });
  }

  Future<void> _remove(String cwd) async {
    setState(() => _busy = true);
    final saved = await widget.broker
        .setSlots(_slots.where((s) => s.cwd != cwd).toList());
    if (!mounted) return;
    setState(() {
      _slots = saved;
      _busy = false;
    });
  }

  @override
  Widget build(BuildContext context) {
    return Shortcuts(
      shortcuts: const {
        SingleActivator(LogicalKeyboardKey.escape): DismissIntent(),
      },
      child: Actions(
        actions: {
          DismissIntent: CallbackAction<DismissIntent>(
            onInvoke: (_) => Navigator.of(context).maybePop(),
          ),
        },
        child: Focus(
          autofocus: true,
          child: Center(
            child: ConstrainedBox(
              constraints: const BoxConstraints(maxWidth: 560, maxHeight: 640),
              child: Container(
                margin: const EdgeInsets.all(24),
                decoration: BoxDecoration(
                  color: _bg,
                  border: Border.all(color: _base),
                  borderRadius: BorderRadius.circular(4),
                  // Read the accent (crt.accent1 == 0xFF00FF66, so byte-identical
                  // under crt) so the dialog bloom is orange under LCARS instead of
                  // a green glow around an otherwise-themed panel. (OP-4 glow holdout.)
                  boxShadow: [
                    BoxShadow(color: _bright.withAlpha(0x66), blurRadius: 24),
                  ],
                ),
                child: DefaultTextStyle(
                  style: TextStyle(
                    fontFamily: kMonoFontFamily,
                    fontFamilyFallback: kMonoFontFallback,
                    color: _base,
                    fontSize: 13,
                  ),
                  child: Column(
                    mainAxisSize: MainAxisSize.min,
                    crossAxisAlignment: CrossAxisAlignment.stretch,
                    children: [
                      _header(context),
                      Flexible(
                        child: SingleChildScrollView(
                          padding: const EdgeInsets.fromLTRB(20, 14, 20, 12),
                          child: Column(
                            crossAxisAlignment: CrossAxisAlignment.stretch,
                            children: [
                              Text(
                                'Crew directories the XO manages. '
                                'Crew spin up and down within these slots.',
                                style: TextStyle(
                                    color: _dim, fontSize: 11, height: 1.4),
                              ),
                              const SizedBox(height: 12),
                              if (_slots.isEmpty && !_busy)
                                Padding(
                                  padding: EdgeInsets.symmetric(vertical: 8),
                                  child: Text('No slots configured.',
                                      style: TextStyle(
                                          color: _dim,
                                          fontStyle: FontStyle.italic)),
                                ),
                              ..._slots.map(_slotRow),
                              const SizedBox(height: 14),
                              OutlinedButton.icon(
                                onPressed: _busy ? null : _add,
                                style: OutlinedButton.styleFrom(
                                  foregroundColor: _base,
                                  side: BorderSide(color: _base),
                                ),
                                icon: const Icon(Icons.add),
                                label: Padding(
                                  padding: EdgeInsets.symmetric(vertical: 8),
                                  child: Text('Add crew slot'),
                                ),
                              ),
                            ],
                          ),
                        ),
                      ),
                    ],
                  ),
                ),
              ),
            ),
          ),
        ),
      ),
    );
  }

  Widget _header(BuildContext context) => Container(
        padding: const EdgeInsets.fromLTRB(20, 16, 12, 14),
        decoration: BoxDecoration(
          color: _panel,
          border: Border(bottom: BorderSide(color: _dim)),
        ),
        child: Row(
          children: [
            Expanded(
              child: Text('CREW SLOTS',
                  style: TextStyle(
                      color: _bright,
                      fontWeight: FontWeight.w700,
                      letterSpacing: 2.5,
                      fontSize: 14)),
            ),
            if (_busy)
              Padding(
                padding: EdgeInsets.only(right: 8),
                child: SizedBox(
                    width: 14,
                    height: 14,
                    child:
                        CircularProgressIndicator(strokeWidth: 2, color: _base)),
              ),
            IconButton(
              onPressed: () => Navigator.of(context).maybePop(),
              icon: Icon(Icons.close, size: 18, color: _dim),
              splashRadius: 16,
              tooltip: 'Close (Esc)',
            ),
          ],
        ),
      );

  Widget _slotRow(SlotInfo s) => Padding(
        padding: const EdgeInsets.symmetric(vertical: 3),
        child: Row(
          children: [
            Container(
              width: 8,
              height: 8,
              margin: const EdgeInsets.only(right: 10),
              decoration: BoxDecoration(
                  color: s.filled ? _bright : _dim, shape: BoxShape.circle),
            ),
            Expanded(child: Text(s.cwd, style: TextStyle(fontSize: 12))),
            if (s.filled)
              Padding(
                padding: EdgeInsets.only(left: 8),
                child: Text('running',
                    style: TextStyle(color: _bright, fontSize: 10)),
              ),
            IconButton(
              icon: Icon(Icons.close, size: 14, color: _dim),
              tooltip: 'Remove slot',
              onPressed: _busy ? null : () => _remove(s.cwd),
            ),
          ],
        ),
      );
}
