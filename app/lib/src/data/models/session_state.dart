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

  /// State-indicator colour.
  /// Green = working, amber = paused waiting for input, red = error,
  /// gray for neutral states (idle/starting/abandoned/ended).
  Color get color => switch (this) {
        SessionState.starting => const Color(0xFF8E8E93),     // systemGray
        SessionState.idle => const Color(0xFF8E8E93),         // systemGray (not working, not waiting)
        SessionState.busyTool => const Color(0xFF34C759),     // systemGreen — working
        SessionState.busyThinking => const Color(0xFF34C759), // systemGreen — working
        SessionState.waitingInput => const Color(0xFFFF9500), // systemOrange — paused
        SessionState.error => const Color(0xFFFF3B30),        // systemRed — error
        SessionState.abandoned => const Color(0xFF636366),    // systemGray2
        SessionState.ended => const Color(0xFF636366),        // systemGray2
      };

  /// True for finished-or-forgotten sessions that should visually recede
  /// (dim the dot + state label, leave content legible).
  bool get isPastTense =>
      this == SessionState.abandoned || this == SessionState.ended;
}
