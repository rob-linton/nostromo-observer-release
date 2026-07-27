/// Shared monospace font stack for the NOSTROMO-LINK UI.
///
/// The sidebar, activity banner and terminal chrome all assume a MONOSPACE
/// face: the WEYLAND-YUTANI emblem box, the `+--+` rules and the TRAFFIC LOG
/// columns are built by counting characters against a measured glyph width
/// (`_charWidth` in bus_sidebar.dart). If the family resolves to a
/// proportional font, the measurement no longer predicts the rendered width
/// and every frame/rule lands on a different column than its neighbours.
///
/// `Menlo` is macOS-only — it does NOT exist on Linux, where an unqualified
/// `fontFamily: 'Menlo'` silently falls back to the default *proportional*
/// sans and the emblem/rules visibly misalign. Keeping Menlo first preserves
/// the exact macOS appearance; the fallbacks are the monospace faces shipped
/// by mainstream Linux desktops (DejaVu on Debian/Ubuntu, Liberation on
/// Fedora/RHEL, Noto/Ubuntu Mono as further backstops).
const String kMonoFontFamily = 'Menlo';

/// Ordered fallbacks used whenever [kMonoFontFamily] is unavailable.
/// Keep every entry monospace — a proportional face here reintroduces the
/// misalignment this list exists to prevent.
const List<String> kMonoFontFallback = <String>[
  'DejaVu Sans Mono',
  'Liberation Mono',
  'Noto Sans Mono',
  'Ubuntu Mono',
  'Courier New',
  'monospace',
];
