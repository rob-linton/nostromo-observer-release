/// Detects the controller's unrecoverable "prompt is too long" error in a
/// rolling tail of pty output. The terminal reports it without modifying the session.
///
/// Requires the "too long" phrase AND a corroborating error signal, so prose
/// merely mentioning it never triggers (the API form is
/// `prompt is too long: N tokens > M maximum`).
///
/// Exclude authentication errors that can appear alongside a compaction failure.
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
