import 'dart:io';

/// Environment variables inherited from another installation cannot enable
/// networking or agent launches. Both require explicit compile-time options.
const reviewBrokerPort = int.fromEnvironment('OBSERVER_REVIEW_BROKER_PORT');
const brokerEnabled = reviewBrokerPort > 0 && reviewBrokerPort <= 65535;
const agentsEnabled =
    brokerEnabled && bool.fromEnvironment('OBSERVER_REVIEW_AGENTS');
const reviewBrokerUrl = 'http://127.0.0.1:$reviewBrokerPort';

String get reviewDirectory {
  final home = Platform.environment['HOME'];
  if (home == null || home.isEmpty) {
    throw StateError('Set HOME to a private review account directory.');
  }
  return '$home/.observer-term-review';
}
