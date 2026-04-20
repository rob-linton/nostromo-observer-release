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

  /// Card border colour.
  ///
  /// Visual hierarchy: neutral / past-tense states use the theme divider,
  /// "calm working" (green) states get a thin tinted border, "needs
  /// attention" (orange/red) states get a bold coloured border. `neutral` is
  /// passed in because `theme.dividerColor` only resolves from a
  /// `BuildContext` — keeps this file free of Flutter-theme imports.
  Color borderColor(Color neutral) => switch (this) {
        SessionState.starting ||
        SessionState.idle ||
        SessionState.abandoned ||
        SessionState.ended =>
          neutral,
        SessionState.busyTool ||
        SessionState.busyThinking =>
          const Color(0xFF34C759).withValues(alpha: 0.8),
        SessionState.waitingInput =>
          const Color(0xFFFF9500).withValues(alpha: 0.9),
        SessionState.error => const Color(0xFFFF3B30).withValues(alpha: 0.9),
      };

  /// Card border width. Pairs with [borderColor] to make the border encode
  /// urgency: 0.5 = neutral, 1.0 = calm working, 2.0 = needs attention.
  double get borderWidth => switch (this) {
        SessionState.starting ||
        SessionState.idle ||
        SessionState.abandoned ||
        SessionState.ended =>
          0.5,
        SessionState.busyTool || SessionState.busyThinking => 1.0,
        SessionState.waitingInput || SessionState.error => 2.0,
      };

  /// True for finished-or-forgotten sessions that should visually recede
  /// (dim the dot + state label, leave content legible).
  bool get isPastTense =>
      this == SessionState.abandoned || this == SessionState.ended;
}
