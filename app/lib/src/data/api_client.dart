import 'package:dio/dio.dart';

import 'models/alert.dart';
import 'models/event.dart';
import 'models/session.dart';

class PromptsResponse {
  final String? headline;
  final List<SessionPrompt> prompts;
  const PromptsResponse({required this.headline, required this.prompts});
}

class ApiClient {
  final Dio _dio;

  ApiClient({String baseUrl = 'http://127.0.0.1:8787', Dio? dio})
      : _dio = dio ??
            Dio(BaseOptions(
              baseUrl: baseUrl,
              connectTimeout: const Duration(seconds: 3),
              receiveTimeout: const Duration(seconds: 10),
              responseType: ResponseType.json,
            ));

  Future<bool> healthz() async {
    final r = await _dio.get<Map<String, dynamic>>('/healthz');
    return r.data?['ok'] == true;
  }

  Future<List<Session>> getSessions() async {
    final r = await _dio.get<List<dynamic>>('/sessions');
    return (r.data ?? []).cast<Map<String, dynamic>>().map(Session.fromJson).toList();
  }

  Future<Session> getSession(String id) async {
    final r = await _dio.get<Map<String, dynamic>>('/sessions/$id');
    return Session.fromJson(r.data!);
  }

  Future<List<Event>> getEvents(String id, {int? sinceId, int limit = 200}) async {
    final r = await _dio.get<List<dynamic>>(
      '/sessions/$id/events',
      queryParameters: {
        'since_id': ?sinceId,
        'limit': limit,
      },
    );
    return (r.data ?? []).cast<Map<String, dynamic>>().map(Event.fromJson).toList();
  }

  Future<PromptsResponse> getPrompts(String id, {int limit = 5}) async {
    final r = await _dio.get<Map<String, dynamic>>(
      '/sessions/$id/prompts',
      queryParameters: {'limit': limit},
    );
    final data = r.data ?? const {};
    final list = (data['prompts'] as List? ?? const [])
        .cast<Map<String, dynamic>>()
        .map(SessionPrompt.fromJson)
        .toList();
    return PromptsResponse(headline: data['headline'] as String?, prompts: list);
  }

  Future<List<Alert>> getUnackAlerts() async {
    final r = await _dio.get<List<dynamic>>(
      '/alerts',
      queryParameters: {'unacknowledged': 1},
    );
    return (r.data ?? []).cast<Map<String, dynamic>>().map(Alert.fromJson).toList();
  }

  Future<bool> ackAlert(int id) async {
    final r = await _dio.post<Map<String, dynamic>>('/alerts/$id/ack');
    return r.data?['ok'] == true;
  }

  /// Ask the daemon to raise the window hosting this session. Returns the
  /// raw response body (`{"ok", "via", "details"}`).
  Future<Map<String, dynamic>> surfaceSession(String id) async {
    final r = await _dio.post<Map<String, dynamic>>('/sessions/$id/surface');
    return r.data ?? const {'ok': false, 'via': 'none', 'details': 'no response'};
  }
}
