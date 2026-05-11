/// Env allowlist for the pty child. The flutter_pty package already passes
/// PATH/HOME/USER/LOGNAME/DISPLAY/LC_TYPE plus sets TERM=xterm-256color and
/// LANG. We add COLORTERM, the synthetic OBSERVER_TERM_PANE_ID identifier,
/// and pass through anything matching the prefixes the orchestrator needs.
///
/// **TERM**: defaults to `xterm-256color` (full features). Earlier in
/// development we suspected xterm.dart was mishandling alt-screen / cursor-
/// save-restore sequences and downgraded TERM as a workaround — but the
/// "artifacts" we were seeing turned out to be a JSON double-encoding bug
/// in the broker's MCP `read_screen` / `read_scrollback` tools (real `\n`
/// bytes becoming literal `\n` chars in the controller's display). With
/// that fixed, full xterm-256color should work without trouble. Override
/// the default with `TERM_FORCE=<value>` if you want to ladder down:
///   xterm-256color  → maximal features (current default)
///   xterm-color     → 16 colors
///   xterm           → 8 colors, no advanced features
///   vt100           → near-minimal, no colors
///   dumb            → most TUIs fall back to plain-text mode
///
/// For role=controller, also injects OBSERVER_TERM_TOKEN so the controller's
/// `claude` session can authenticate to the broker's MCP server.
library;

import 'dart:io';

Map<String, String> buildEnvAllowlist({
  required String paneId,
  required bool isController,
  String? brokerToken,
}) {
  final termOverride = Platform.environment['TERM_FORCE'] ?? 'xterm';
  final out = <String, String>{
    'TERM': termOverride,
    'COLORTERM': 'truecolor',
    'OBSERVER_TERM_PANE_ID': paneId,
  };
  const exactKeys = {
    'SHELL',
    'CLAUDE_CODE_AUTO_COMPACT_WINDOW',
    'LC_ALL',
    'LC_CTYPE',
    'ANTHROPIC_MODEL',
    'EDITOR',
    'VISUAL',
  };
  const prefixes = ['GIT_AUTHOR_', 'GIT_COMMITTER_'];
  for (final entry in Platform.environment.entries) {
    if (exactKeys.contains(entry.key) ||
        prefixes.any((p) => entry.key.startsWith(p))) {
      out[entry.key] = entry.value;
    }
  }
  if (isController && brokerToken != null && brokerToken.isNotEmpty) {
    out['OBSERVER_TERM_TOKEN'] = brokerToken;
  }
  final agent = '${source['HOME'] ?? '/tmp'}/.nostromo-review-agent';
  out['CLAUDE_CONFIG_DIR'] = agent;
  out['CLAUDE_SECURESTORAGE_CONFIG_DIR'] = agent;
  return out;
}
