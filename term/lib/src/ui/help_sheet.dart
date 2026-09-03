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

// NOSTROMO-LINK phosphor palette (mirrors bus_sidebar.dart).
const _bg = Color(0xFF02160A);
const _panel = Color(0xFF041F0E);
const _bright = Color(0xFF00FF66);
const _base = Color(0xFF33CC55);
const _dim = Color(0xFF1E7A38);
const _amber = Color(0xFFE5C100);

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
                  boxShadow: const [
                    BoxShadow(color: Color(0x6600FF66), blurRadius: 24),
                  ],
                ),
                child: DefaultTextStyle(
                  style: const TextStyle(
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
                                'A controller session drives up to four worker '
                                'panes running Claude Code in parallel. The '
                                'controller reads each screen, keeps the fleet '
                                'moving, and never lets a pane sit idle.',
                              ),
                              _section('Controller commands'),
                              ..._commands.map(_commandRow),
                              _section('Keyboard shortcuts'),
                              ..._shortcuts.map(_shortcutRow),
                              _section('Panes'),
                              _legendRow(_amber, 'Controller',
                                  'amber — orchestrates, never executes'),
                              _legendRow(_bright, 'Worker',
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
        decoration: const BoxDecoration(
          color: _panel,
          border: Border(bottom: BorderSide(color: _dim)),
        ),
        child: Row(
          children: [
            const Expanded(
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
              icon: const Icon(Icons.close, size: 18, color: _dim),
              splashRadius: 16,
              tooltip: 'Close (Esc)',
            ),
          ],
        ),
      );

  Widget _prose(String text) => Padding(
        padding: const EdgeInsets.only(bottom: 4),
        child: Text(text, style: const TextStyle(color: _base, height: 1.55)),
      );

  Widget _section(String title) => Padding(
        padding: const EdgeInsets.only(top: 22, bottom: 10),
        child: Row(
          crossAxisAlignment: CrossAxisAlignment.center,
          children: [
            Text(
              title.toUpperCase(),
              style: const TextStyle(
                color: _amber,
                fontWeight: FontWeight.w700,
                letterSpacing: 2,
                fontSize: 11,
              ),
            ),
            const SizedBox(width: 12),
            const Expanded(child: Divider(color: _dim, height: 1)),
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
                  style: const TextStyle(
                      color: _bright, fontWeight: FontWeight.w600)),
            ),
            Expanded(child: Text(c.$2, style: const TextStyle(color: _base))),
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
            Expanded(child: Text(s.$2, style: const TextStyle(color: _base))),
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
            style: const TextStyle(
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
                      const TextStyle(color: _bright, fontWeight: FontWeight.w600)),
            ),
            Expanded(child: Text(desc, style: const TextStyle(color: _base))),
          ],
        ),
      );

  Widget _footer(BuildContext context) => Container(
        padding: const EdgeInsets.symmetric(horizontal: 24, vertical: 12),
        decoration: const BoxDecoration(
          color: _panel,
          border: Border(top: BorderSide(color: _dim)),
        ),
        child: Text(
          'Esc or ${appShortcutLabel('/')} to close · reopen anytime with '
          '${appShortcutLabel('/')}',
          style: const TextStyle(color: _dim, fontSize: 11),
        ),
      );

  // ---- content ----------------------------------------------------------

  static const List<(String, String)> _commands = [
    ('/nostromo-standup', 'Start the fleet loops (tick · super-tick · watchdog).'),
    ('/nostromo-standdown', 'Stop all fleet loops. Workers keep running.'),
    ('/new-master-plan', 'Split the plan across the available worker slots.'),
    ('/orchestrate · /tick', 'Low-level loop controls (standup wraps these).'),
  ];

  // Shortcut labels resolve per-platform via appShortcutLabel: ⌘<key> on macOS,
  // Ctrl+Shift+<key> on Linux.
  static final List<(String, String)> _shortcuts = [
    (appShortcutLabel('T'), 'New term window'),
    (appShortcutLabel('P'), 'Pause / resume the controller loop'),
    (appShortcutLabel('B'), 'Cycle sidebar: docked → fullscreen → hidden'),
    (appShortcutLabel('S'), 'Hold this pane (orchestrator skips it)'),
    (appShortcutLabel('K'), 'Fleet slots — add/remove worker dirs (controller)'),
    (appShortcutLabel('L'), 'Window-layout presets (save / apply)'),
    (appShortcutLabel('C'), 'Copy the terminal selection'),
    (appShortcutLabel('/'), 'This quick reference'),
    ('Option+Enter', 'Insert a newline without submitting'),
    ('Shift+Enter', 'Insert a newline without submitting'),
  ];
}
