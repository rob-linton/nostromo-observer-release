/// Detects the controller's unrecoverable "prompt is too long" error in a
/// rolling tail of pty output. The term answers it with /clear plus a
/// kickstarter prompt, which destroys the controller's context, so a match
/// must be the real overflow and nothing else.
///
/// Requires the "too long" phrase AND a corroborating error signal, so prose
/// merely mentioning it never triggers (the API form is
/// `prompt is too long: N tokens > M maximum`).
///
/// A login failure is excluded (panele159:K2). During the 09-24/25 outage
/// Claude Code printed "Prompt is too long · automatic compaction failed:
/// Please run /login · API Error: 401 OAuth access token has been revoked",
/// and the old check fired /clear five times: each one wiped the controller's
/// context and each kickstarter died on the same 401. /clear cannot fix a
/// revoked or expired login; only a working login (account failover, or the
/// operator running /login) can.
bool isFatalContextError(String s) {
  final l = s.toLowerCase();
  final tooLong = l.contains('prompt is too long') ||
      l.contains('prompt too long') ||
      l.contains('input is too long');
  if (!tooLong) return false;
  if (isAuthFailure(l)) return false;
  return l.contains('tokens >') || l.contains('error') || l.contains('maximum');
}

/// True when [s] shows the API refusing the login rather than the prompt.
bool isAuthFailure(String s) {
  final l = s.toLowerCase();
  return l.contains('please run /login') ||
      l.contains('oauth access token') ||
      l.contains('authentication_error') ||
      l.contains('invalid api key') ||
      RegExp(r'api error:\s*401\b').hasMatch(l);
}
