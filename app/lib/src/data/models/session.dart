import 'session_state.dart';

/// One session card's data.
class Session {
  final String sessionId;
  final String cwd;
  final String projectName;
  final double startedAt;
  final double lastEventAt;
  final int lastEventId;
  final double? endedAt;
  final String? label;
  final SessionState state;
  final List<SessionPrompt> lastPrompts;
  final String? currentTool;
  /// First user prompt since the last conversation reset (compact boundary
  /// or session start). Rendered as the bold subtitle under the cwd on each
  /// tile. `null` until the session has at least one prompt.
  final String? headline;

  const Session({
    required this.sessionId,
    required this.cwd,
    required this.projectName,
    required this.startedAt,
    required this.lastEventAt,
    required this.lastEventId,
    required this.state,
    this.endedAt,
    this.label,
    this.lastPrompts = const [],
    this.currentTool,
    this.headline,
  });

  String get displayName => label?.isNotEmpty == true ? label! : projectName;

  Session copyWith({
    SessionState? state,
    double? lastEventAt,
    int? lastEventId,
    double? endedAt,
    String? label,
    List<SessionPrompt>? lastPrompts,
    String? currentTool,
    String? headline,
    bool resetCurrentTool = false,
    bool resetHeadline = false,
  }) {
    return Session(
      sessionId: sessionId,
      cwd: cwd,
      projectName: projectName,
      startedAt: startedAt,
      lastEventAt: lastEventAt ?? this.lastEventAt,
      lastEventId: lastEventId ?? this.lastEventId,
      endedAt: endedAt ?? this.endedAt,
      label: label ?? this.label,
      state: state ?? this.state,
      lastPrompts: lastPrompts ?? this.lastPrompts,
      currentTool: resetCurrentTool ? null : (currentTool ?? this.currentTool),
      headline: resetHeadline ? null : (headline ?? this.headline),
    );
  }

  /// Parse from a session row emitted by `/sessions` or `/ws` snapshot.
  factory Session.fromJson(Map<String, dynamic> j) {
    final prompts = (j['last_prompts'] as List?)
            ?.cast<Map<String, dynamic>>()
            .map(SessionPrompt.fromJson)
            .toList() ??
        const <SessionPrompt>[];
    final stateStr = j['state'] as String?;
    return Session(
      sessionId: j['session_id'] as String,
      cwd: j['cwd'] as String? ?? '',
      projectName: j['project_name'] as String? ?? '',
      startedAt: (j['started_at'] as num?)?.toDouble() ?? 0.0,
      lastEventAt: (j['last_event_at'] as num?)?.toDouble() ?? 0.0,
      lastEventId: (j['last_event_id'] as num?)?.toInt() ?? 0,
      endedAt: (j['ended_at'] as num?)?.toDouble(),
      label: j['label'] as String?,
      state: stateStr != null ? SessionState.fromWire(stateStr) : SessionState.starting,
      lastPrompts: prompts,
      headline: j['headline'] as String?,
    );
  }
}

class SessionPrompt {
  final double ts;
  final String? prompt;
  const SessionPrompt({required this.ts, this.prompt});

  factory SessionPrompt.fromJson(Map<String, dynamic> j) => SessionPrompt(
        ts: (j['ts'] as num?)?.toDouble() ?? 0.0,
        prompt: j['prompt'] as String?,
      );
}
