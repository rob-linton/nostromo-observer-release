/// Review-only persistence in ~/.observer-term-review/term-settings.json.
library;

import 'dart:convert';
import 'dart:io';

import '../../review_config.dart';

import 'nostromo_tokens.dart';

class ThemeSettings {
  static File _file() {
    return File('$reviewDirectory/term-settings.json');
  }

  /// Read the persisted skin (falling back to the env seed, then crt) and make
  /// it the active skin. Call once before `runApp`.
  static Future<void> init() async {
    setNostromoSkin(await load());
  }

  /// The resolved skin: persisted file → OBSERVER_TERM_THEME env → crt.
  static Future<NostromoSkin> load() async {
    // 1) persisted choice
    try {
      final f = _file();
      if (await f.exists()) {
        final m = jsonDecode(await f.readAsString());
        if (m is Map) {
          final s = NostromoSkinId.fromId(m['theme'] as String?);
          if (s != null) return s;
        }
      }
    } catch (_) {
      // fall through to env / default
    }
    // 2) env first-launch default
    final envSkin = NostromoSkinId.fromId(Platform.environment['OBSERVER_TERM_THEME']);
    if (envSkin != null) return envSkin;
    // 3) default
    return NostromoSkin.crt;
  }

  /// Persist + activate a skin (used by a future picker; not wired to UI yet).
  static Future<void> save(NostromoSkin skin) async {
    setNostromoSkin(skin);
    try {
      final f = _file();
      await f.parent.create(recursive: true);
      await f.writeAsString(jsonEncode({'theme': skin.id}));
    } catch (_) {
      // best-effort; a persistence failure must never crash the term
    }
  }
}
