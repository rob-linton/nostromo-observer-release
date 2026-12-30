library;

import 'dart:io';

import 'package:flutter/services.dart';
import 'package:flutter/widgets.dart';

final bool _useMeta = Platform.isMacOS;

ShortcutActivator appShortcut(LogicalKeyboardKey key) => _useMeta
    ? SingleActivator(key, meta: true, includeRepeats: false)
    : SingleActivator(key, control: true, shift: true, includeRepeats: false);

String appShortcutLabel(String key) => _useMeta ? '⌘$key' : 'Ctrl+Shift+$key';

bool isAppModifierPressed(HardwareKeyboard kb) {
  if (_useMeta) {
    return kb.isMetaPressed && !kb.isControlPressed && !kb.isAltPressed;
  }
  return kb.isControlPressed &&
      kb.isShiftPressed &&
      !kb.isMetaPressed &&
      !kb.isAltPressed;
}
