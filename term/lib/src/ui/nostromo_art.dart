/// NOSTROMO-LINK fan art — hand-authored ASCII, phosphor-rendered by the
/// sidebar. Transformative text art (no bundled raster/IP assets). Every line
/// is kept within ~28 monospace columns so it fits the 260px sidebar rail
/// without wrapping.
library;

/// A stylised commercial-towing-vessel silhouette (the Nostromo is a refinery
/// hauler — boxy bridge up front, long ore-processing spine behind). Drawn
/// line-by-line during the power-on boot crawl, then a compact emblem persists.
const List<String> kNostromoShip = [
  r'        _____',
  r'     __/_____\__',
  r'  __/  NOSTROMO  \____',
  r' /  ::   ::   ::   :: \__',
  r'<____   180924609   ____>',
  r'     \______________/',
  r'      /__|      |__\',
  r'      [==]      [==]',
];

/// Compact 3-line mark that stays in the header rail after boot.
const List<String> kNostromoEmblem = [
  r'  __/ NOSTROMO \__',
  r' <  180924609   >',
  r'  \____________/',
];

/// WEYLAND-YUTANI emblem for the persistent sidebar header — a boxed
/// winged-pillar mark over the corporate name. Rendered FittedBox-scaled by the
/// sidebar so it spans the full rail width when docked and scales up (centered)
/// when the sidebar is fullscreen. Every line is the SAME length so the frame
/// stays rectangular under uniform scaling.
const List<String> kWeylandYutaniLogo = [
  r'+--------------------+',
  r'|   \\\\  ||  ////   |',
  r'|     \\\\||////     |',
  r'|   WEYLAND-YUTANI   |',
  r'+--------------------+',
];

/// Weyland-Yutani corporate tag — pinned faint in the footer.
const String kWeylandYutani = 'WEYLAND-YUTANI · BUILDING BETTER WORLDS';

/// Power-on banner lines, revealed in sequence before the ship.
const List<String> kBootCrawl = [
  'MU/TH/UR 6000',
  'WEYLAND-YUTANI CORP.',
  '> ESTABLISHING BUS LINK ...',
  '> LINK ESTABLISHED',
];
