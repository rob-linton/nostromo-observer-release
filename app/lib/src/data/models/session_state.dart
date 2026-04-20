import 'package:flutter/painting.dart';

/// Mirror of `backend::models::SessionState` — same wire strings.
enum SessionState {
  starting,
  idle,
  busyTool,
  busyThinking,
  waitingInput,
  error,
  abandoned,
  ended;

  static SessionState fromWire(String s) {
    switch (s) {
      case 'starting':
        return SessionState.starting;
      case 'idle':
        return SessionState.idle;
      case 'busy_tool':
        return SessionState.busyTool;
      case 'busy_thinking':
        return SessionState.busyThinking;
      case 'waiting_input':
        return SessionState.waitingInput;
      case 'error':
        return SessionState.error;
      case 'abandoned':
        return SessionState.abandoned;
      case 'ended':
        return SessionState.ended;
      default:
        return SessionState.starting;
    }
  }

  /// User-facing label for the card header.
  String get label => switch (this) {
        SessionState.starting => 'starting',
        SessionState.idle => 'idle',
        SessionState.busyTool => 'busy',
        SessionState.busyThinking => 'thinking',
        SessionState.waitingInput => 'waiting for input',
        SessionState.error => 'error',
        SessionState.abandoned => 'abandoned',
        SessionState.ended => 'ended',
      };

  /// State-indicator colour (macOS system palette).
  Color get color => switch (this) {
        SessionState.starting => const Color(0xFFAF52DE), // systemPurple
        SessionState.idle => const Color(0xFF34C759),     // systemGreen
        SessionState.busyTool => const Color(0xFF007AFF), // systemBlue
        SessionState.busyThinking => const Color(0xFF007AFF),
        SessionState.waitingInput => const Color(0xFFFF9500), // systemOrange
        SessionState.error => const Color(0xFFFF3B30),    // systemRed
        SessionState.abandoned => const Color(0xFF8E8E93),// systemGray
        SessionState.ended => const Color(0xFF636366),    // systemGray2
      };
}
