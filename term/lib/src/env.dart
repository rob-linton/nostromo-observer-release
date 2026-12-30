/// Explicit child environment for opt-in live sessions. Never copy complete
/// families of shell variables or pass a broker credential to the agent.
library;

import 'dart:io';

import 'cost_levers.dart';
import 'review_config.dart';

Map<String, String> buildEnvAllowlist({
  required String paneId,
  Map<String, String>? env,
}) {
  final source = env ?? Platform.environment;
  const allowed = {
    'PATH',
    'HOME',
    'USER',
    'LOGNAME',
    'SHELL',
    'LANG',
    'LC_ALL',
    'LC_CTYPE',
    'CLAUDE_CODE_AUTO_COMPACT_WINDOW',
  };
  return {
    for (final key in allowed)
      if (source[key] != null) key: source[key]!,
    'TERM': source['TERM_FORCE'] ?? 'xterm',
    'COLORTERM': 'truecolor',
    'OBSERVER_TERM_PANE_ID': paneId,
    'CLAUDE_CONFIG_DIR': '$reviewDirectory/agent-config',
    ...compactEnv(source),
  };
}
