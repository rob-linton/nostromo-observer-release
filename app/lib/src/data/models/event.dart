/// Minimal event row for timeline use. Raw payload omitted — fetched on demand.
class Event {
  final int id;
  final double ts;
  final String sessionId;
  final String hookEvent;
  final String? notificationKind;
  final String? toolName;
  final String? toolUseId;
  final String cwd;
  final String? summary;

  const Event({
    required this.id,
    required this.ts,
    required this.sessionId,
    required this.hookEvent,
    required this.cwd,
    this.notificationKind,
    this.toolName,
    this.toolUseId,
    this.summary,
  });

  factory Event.fromJson(Map<String, dynamic> j) => Event(
        id: (j['id'] as num).toInt(),
        ts: (j['ts'] as num).toDouble(),
        sessionId: j['session_id'] as String,
        hookEvent: j['hook_event'] as String,
        notificationKind: j['notification_kind'] as String?,
        toolName: j['tool_name'] as String?,
        toolUseId: j['tool_use_id'] as String?,
        cwd: j['cwd'] as String? ?? '',
        summary: j['summary'] as String?,
      );
}
