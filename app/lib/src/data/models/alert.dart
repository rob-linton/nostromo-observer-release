enum AlertKind {
  waitingInput,
  error,
  idleAfterWait;

  static AlertKind fromWire(String s) => switch (s) {
        'waiting_input' => AlertKind.waitingInput,
        'error' => AlertKind.error,
        'idle_after_wait' => AlertKind.idleAfterWait,
        _ => AlertKind.waitingInput,
      };
}

class Alert {
  final int id;
  final double ts;
  final String sessionId;
  final AlertKind kind;
  final int triggerEventId;
  final bool acknowledged;

  const Alert({
    required this.id,
    required this.ts,
    required this.sessionId,
    required this.kind,
    required this.triggerEventId,
    this.acknowledged = false,
  });

  factory Alert.fromJson(Map<String, dynamic> j) => Alert(
        id: (j['id'] as num).toInt(),
        ts: (j['ts'] as num).toDouble(),
        sessionId: j['session_id'] as String,
        kind: AlertKind.fromWire(j['kind'] as String),
        triggerEventId: (j['trigger_event_id'] as num).toInt(),
        acknowledged: j['acknowledged'] as bool? ?? false,
      );
}
