/// NOSTROMO quick-reference sheet — an in-app manual reachable from the launch
/// screen and any term window (⌘/ on macOS, Ctrl+Shift+/ on Linux). Deliberately
/// self-contained and light: one dialog, data-driven rows, the same green-
/// phosphor palette as the NOSTROMO-LINK sidebar so it reads as part of the
/// same instrument rather than a stock Material alert.
library;

import 'package:flutter/material.dart';
import 'package:flutter/services.dart';

import '../shortcuts.dart';
import 'mono_font.dart';
import 'theme/nostromo_tokens.dart';

// NOSTROMO-LINK phosphor palette — sourced from the active skin's NostromoTokens
// (PR-1, OP-4). Was a verbatim copy of bus_sidebar.dart's consts; now single-
// sourced from the token seam. crt carries today's exact values → byte-identical.
NostromoTokens get _tk => nostromoTokens;
Color get _bg => _tk.ground;
Color get _panel => _tk.panel;
Color get _bright => _tk.accent1;
Color get _base => _tk.text;
Color get _dim => _tk.textDim;
Color get _amber => _tk.warn;

/// Show the NOSTROMO quick-reference dialog. Idempotent — safe to call while
/// one is already open (the barrier dismiss + Esc both close it).
Future<void> showNostromoHelp(BuildContext context) {
  return showDialog<void>(
    context: context,
    barrierColor: Colors.black.withValues(alpha: 0.72),
    builder: (_) => const _HelpDialog(),
  );
}

class _HelpDialog extends StatelessWidget {
  const _HelpDialog();

  @override
  Widget build(BuildContext context) {
    // Esc closes; keep focus here so the shortcut fires even with nothing else
    // focused inside the dialog.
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
              constraints: const BoxConstraints(maxWidth: 620, maxHeight: 720),
              child: Container(
                margin: const EdgeInsets.all(24),
                decoration: BoxDecoration(
                  color: _bg,
                  border: Border.all(color: _base, width: 1),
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
                    height: 1.5,
                  ),
                  child: Column(
                    mainAxisSize: MainAxisSize.min,
                    crossAxisAlignment: CrossAxisAlignment.stretch,
                    children: [
                      _header(context),
                      Flexible(
                        child: SingleChildScrollView(
                          padding: const EdgeInsets.fromLTRB(24, 18, 24, 8),
                          child: Column(
                            crossAxisAlignment: CrossAxisAlignment.stretch,
                            children: [
                              _prose(
                                'An XO session drives up to four crew '
                                'panes running Claude Code in parallel. The '
                                'XO reads each screen, keeps the fleet '
                                'moving, and never lets a pane sit idle.',
                              ),
                              _section('XO commands'),
                              ..._commands.map(_commandRow),
                              _section('Keyboard shortcuts'),
                              ..._shortcuts.map(_shortcutRow),
                              _section('Panes'),
                              _legendRow(_amber, 'XO',
                                  'amber — orchestrates, never executes'),
                              _legendRow(_bright, 'Crew',
                                  'green — does the work in its own repo'),
                              const SizedBox(height: 8),
                            ],
                          ),
                        ),
                      ),
                      _footer(context),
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
        padding: const EdgeInsets.fromLTRB(24, 18, 16, 16),
        decoration: BoxDecoration(
          color: _panel,
          border: Border(bottom: BorderSide(color: _dim)),
        ),
        child: Row(
          children: [
            Expanded(
              child: Text(
                'NOSTROMO · QUICK REFERENCE',
                style: TextStyle(
                  color: _bright,
                  fontWeight: FontWeight.w700,
                  letterSpacing: 2.5,
                  fontSize: 14,
                ),
              ),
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

  Widget _prose(String text) => Padding(
        padding: const EdgeInsets.only(bottom: 4),
        child: Text(text, style: TextStyle(color: _base, height: 1.55)),
      );

  Widget _section(String title) => Padding(
        padding: const EdgeInsets.only(top: 22, bottom: 10),
        child: Row(
          crossAxisAlignment: CrossAxisAlignment.center,
          children: [
            Text(
              title.toUpperCase(),
              style: TextStyle(
                color: _amber,
                fontWeight: FontWeight.w700,
                letterSpacing: 2,
                fontSize: 11,
              ),
            ),
            const SizedBox(width: 12),
            Expanded(child: Divider(color: _dim, height: 1)),
          ],
        ),
      );

  Widget _commandRow((String, String) c) => Padding(
        padding: const EdgeInsets.symmetric(vertical: 4),
        child: Row(
          crossAxisAlignment: CrossAxisAlignment.start,
          children: [
            SizedBox(
              width: 190,
              child: Text(c.$1,
                  style: TextStyle(
                      color: _bright, fontWeight: FontWeight.w600)),
            ),
            Expanded(child: Text(c.$2, style: TextStyle(color: _base))),
          ],
        ),
      );

  Widget _shortcutRow((String, String) s) => Padding(
        padding: const EdgeInsets.symmetric(vertical: 4),
        child: Row(
          crossAxisAlignment: CrossAxisAlignment.start,
          children: [
            SizedBox(
              width: 150,
              child: Container(
                alignment: Alignment.centerLeft,
                child: _key(s.$1),
              ),
            ),
            Expanded(child: Text(s.$2, style: TextStyle(color: _base))),
          ],
        ),
      );

  Widget _key(String label) => Container(
        padding: const EdgeInsets.symmetric(horizontal: 8, vertical: 2),
        decoration: BoxDecoration(
          color: _panel,
          border: Border.all(color: _dim),
          borderRadius: BorderRadius.circular(3),
        ),
        child: Text(label,
            style: TextStyle(
                color: _bright, fontSize: 12, fontWeight: FontWeight.w600)),
      );

  Widget _legendRow(Color dot, String name, String desc) => Padding(
        padding: const EdgeInsets.symmetric(vertical: 4),
        child: Row(
          children: [
            Container(
              width: 10,
              height: 10,
              margin: const EdgeInsets.only(right: 12),
              decoration: BoxDecoration(color: dot, shape: BoxShape.circle),
            ),
            SizedBox(
              width: 110,
              child: Text(name,
                  style:
                      TextStyle(color: _bright, fontWeight: FontWeight.w600)),
            ),
            Expanded(child: Text(desc, style: TextStyle(color: _base))),
          ],
        ),
      );

  Widget _footer(BuildContext context) => Container(
        padding: const EdgeInsets.symmetric(horizontal: 24, vertical: 12),
        decoration: BoxDecoration(
          color: _panel,
          border: Border(top: BorderSide(color: _dim)),
        ),
        child: Text(
          'Esc or ${appShortcutLabel('/')} to close · reopen anytime with '
          '${appShortcutLabel('/')}',
          style: TextStyle(color: _dim, fontSize: 11),
        ),
      );

  // ---- content ----------------------------------------------------------

  static const List<(String, String)> _commands = [
    ('/nostromo-standup', 'Start the fleet loops (tick · super-tick · watchdog).'),
    ('/nostromo-standdown', 'Stop all fleet loops. Crew keep running.'),
    ('/new-master-plan', 'Split the plan across the available crew slots.'),
    ('/orchestrate · /tick', 'Low-level loop controls (standup wraps these).'),
  ];

  // Shortcut labels resolve per-platform via appShortcutLabel: ⌘<key> on macOS,
  // Ctrl+Shift+<key> on Linux.
  static final List<(String, String)> _shortcuts = [
    (appShortcutLabel('T'), 'New term window'),
    (appShortcutLabel('P'), 'Hard-pause this crew pane (⏸ · XO skips it)'),
    (appShortcutLabel('B'), 'Cycle sidebar: docked → fullscreen → hidden'),
    (appShortcutLabel('S'), 'Hold this pane (orchestrator skips it)'),
    (appShortcutLabel('K'), 'Crew slots — add/remove crew dirs (XO)'),
    (appShortcutLabel('L'), 'Window-layout presets (save / apply)'),
    (appShortcutLabel('C'), 'Copy the terminal selection'),
    (appShortcutLabel('/'), 'This quick reference'),
    ('Option+Enter', 'Insert a newline without submitting'),
    ('Shift+Enter', 'Insert a newline without submitting'),
  ];
}
