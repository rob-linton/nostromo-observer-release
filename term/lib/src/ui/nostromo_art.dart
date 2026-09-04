/// NOSTROMO-LINK fan art — hand-authored ASCII, phosphor-rendered by the
/// sidebar. Transformative text art (no bundled raster/IP assets). Every line
/// is kept within ~28 monospace columns so it fits the docked sidebar rail
/// (kSidebarDockedWidth = 312px) without wrapping; the emblem box is computed
/// to the live rail width and centers the art, so a wider rail just adds margin.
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

/// Interior rows of the sidebar header emblem — a winged-pillar mark over the
/// SHIP name, WITHOUT borders or pipes. The sidebar frames these
/// in a procedural `+--+` / `| |` box sized to the rail width and rendered at
/// the SAME body font size as the rest of the sidebar (no scaling), centring
/// each row inside the box. Keep each row narrow (<= ~16 cols) so it centres
/// cleanly even in the docked rail.
///
/// The caption is the ship, not the corporation (operator directive
/// 2026-07-27) — the corporate tag still appears faint in the footer via
/// [kWeylandYutani], so the rail reads NOSTROMO first.
const List<String> kEmblemRows = [
  r'\\\\  ||  ////',
  r'\\\\||////',
  r'NOSTROMO',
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
