import 'dart:async';

import 'package:audioplayers/audioplayers.dart';
import 'package:flutter/foundation.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';

import '../data/models/alert.dart';
import '../data/models/ws_message.dart';
import '../state/providers.dart';

/// Listens for `WsAlert` messages on the shared WS stream and plays a macOS
/// system sound. Visual pulse is driven separately by `alertingSessionsProvider`
/// via `SessionCard`.
class AlertService {
  final Ref ref;
  final AudioPlayer _player = AudioPlayer();
  StreamSubscription? _sub;
  bool _muted = false;
  Timer? _muteExpiry;

  AlertService(this.ref) {
    _sub = ref.read(wsClientProvider).stream.listen((m) {
      if (m is WsAlert) _onAlert(m);
    });
  }

  void _onAlert(WsAlert a) {
    if (_muted) return;
    final asset = _soundFor(a.kind);
    _player.play(DeviceFileSource(asset)).catchError((Object e) {
      debugPrint('bell play failed: $e');
    });
  }

  /// Path lookup. macOS system sounds work as plain AIFF files.
  String _soundFor(AlertKind kind) {
    switch (kind) {
      case AlertKind.waitingInput:
        return '/System/Library/Sounds/Tink.aiff';
      case AlertKind.idleAfterWait:
        return '/System/Library/Sounds/Glass.aiff';
      case AlertKind.error:
        return '/System/Library/Sounds/Sosumi.aiff';
    }
  }

  void toggleMute() => setMuted(!_muted);

  void setMuted(bool v) {
    _muted = v;
    _muteExpiry?.cancel();
    _muteExpiry = null;
  }

  void muteFor(Duration d) {
    _muted = true;
    _muteExpiry?.cancel();
    _muteExpiry = Timer(d, () {
      _muted = false;
    });
  }

  bool get muted => _muted;

  void dispose() {
    _sub?.cancel();
    _muteExpiry?.cancel();
    _player.dispose();
  }
}

final alertServiceProvider = Provider<AlertService>((ref) {
  final svc = AlertService(ref);
  ref.onDispose(svc.dispose);
  return svc;
});

/// Tiny reactive wrapper so the toolbar mute button can `setState` via Riverpod.
class MuteController extends StateNotifier<bool> {
  final Ref ref;
  MuteController(this.ref) : super(false);
  void toggle() {
    state = !state;
    ref.read(alertServiceProvider).setMuted(state);
  }
}

final muteControllerProvider =
    StateNotifierProvider<MuteController, bool>((ref) => MuteController(ref));
