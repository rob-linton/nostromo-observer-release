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
/// For role=controller, also injects OBSERVER_TERM_TOKEN (broker bearer auth)
/// plus OBSERVER_TERM_BROKER_URL and NOSTROMO_BROKER_MCP_URL — the broker's own
/// URL for THIS session. `.mcp.json` expands `${NOSTROMO_BROKER_MCP_URL}` and the
/// controller-side curl tooling (nostromo-watchdog, coordination-hints checks)
/// reads `$OBSERVER_TERM_BROKER_URL`, so a controller reaches its own broker port
/// rather than a hardcoded 8910 — this is what lets multiple logged-in NOSTROMO
/// instances run on one host (see repo-root setup.sh and the nostromo-stack
/// skill, MultiInstance.md).
library;

import 'dart:io';

import 'cost_levers.dart';

Map<String, String> buildEnvAllowlist({
  required String paneId,
  required bool isController,
  String? brokerToken,
  String? brokerBaseUrl,
  Map<String, String>? env, // override the source env (tests); defaults to real
}) {
  final source = env ?? Platform.environment;
  final termOverride = source['TERM_FORCE'] ?? 'xterm';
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
  // Auth/billing guard (Phase C): NEVER pass through env vars that would
  // override the OAuth creds file. `ANTHROPIC_API_KEY` / `ANTHROPIC_AUTH_TOKEN`
  // flip a pane to pay-per-token API billing (real money) instead of the Max
  // subscription; a static `CLAUDE_CODE_OAUTH_TOKEN` pins auth to that token and
  // defeats account-failover (which swaps the creds FILE, expecting claude to
  // re-read it). Every pane — controller AND worker, pty AND headless — must
  // authenticate from ~/.nostromo-review-agent/.credentials.json (the subscription, which is
  // failover-swappable). Denied even though they match the ANTHROPIC_/CLAUDE_
  // prefixes below, so a stray key in the operator's shell can't leak in.
  const denyKeys = {
    'ANTHROPIC_API_KEY',
    'ANTHROPIC_AUTH_TOKEN',
    'CLAUDE_CODE_OAUTH_TOKEN',
  };
  const prefixes = ['GIT_AUTHOR_', 'GIT_COMMITTER_'];
  for (final entry in source.entries) {
    if (denyKeys.contains(entry.key)) continue;
    if (exactKeys.contains(entry.key) ||
        prefixes.any((p) => entry.key.startsWith(p))) {
      out[entry.key] = entry.value;
    }
  }
  // Token cost: every session compacts at a lower ceiling (cost_levers.dart).
  out.addAll(compactEnv(source));
  if (isController && brokerToken != null && brokerToken.isNotEmpty) {
    out['OBSERVER_TERM_TOKEN'] = brokerToken;
  }
  // Controller-only: hand the session its own broker URL so `.mcp.json`
  // (`${NOSTROMO_BROKER_MCP_URL}`) and controller-side curl tooling target THIS
  // broker's port. Workers have no MCP, so they don't need it.
  if (isController && brokerBaseUrl != null && brokerBaseUrl.isNotEmpty) {
    final base = brokerBaseUrl.endsWith('/')
        ? brokerBaseUrl.substring(0, brokerBaseUrl.length - 1)
        : brokerBaseUrl;
    out['OBSERVER_TERM_BROKER_URL'] = base;
    out['NOSTROMO_BROKER_MCP_URL'] = '$base/mcp';
  }
  final agent = '${source['HOME'] ?? '/tmp'}/.nostromo-review-agent';
  out['CLAUDE_CONFIG_DIR'] = agent;
  out['CLAUDE_SECURESTORAGE_CONFIG_DIR'] = agent;
  return out;
}
