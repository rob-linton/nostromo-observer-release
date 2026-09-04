// colours.mjs — per-ship hues with TEXT TWINS (§9.7 "Every colour has a text twin";
// "Ten harness hues must be colour-blind distinguishable, which is why the hue is
// always paired with the callsign text"). A pure ES module; node --test covers it.
//
// The palette is Paul Tol's colour-blind-safe qualitative set (bright + a few muted
// extras) — 10 distinct hues chosen to stay distinguishable under deuteranopia /
// protanopia. Each hue carries a `name` so a card NEVER relies on colour alone: the
// nameplate shows the callsign (and, where helpful, the colour name) beside the hue.

export const PALETTE = [
  { hex: '#4477AA', name: 'blue' },
  { hex: '#EE6677', name: 'red' },
  { hex: '#228833', name: 'green' },
  { hex: '#CCBB44', name: 'yellow' },
  { hex: '#66CCEE', name: 'cyan' },
  { hex: '#AA3377', name: 'purple' },
  { hex: '#EE8866', name: 'orange' },
  { hex: '#44BB99', name: 'teal' },
  { hex: '#AAAA00', name: 'olive' },
  { hex: '#BBBBBB', name: 'grey' },
];

/** The palette entry for a ship at a given (stable, pin-ordered) index. Wraps at 10
 *  — a fleet larger than the palette reuses hues, which is why the callsign text
 *  twin is mandatory, not decorative. */
export function assignColour(index) {
  return PALETTE[((index % PALETTE.length) + PALETTE.length) % PALETTE.length];
}

/** A ship's colour: an explicit per-ship override (SETTINGS) if set, else the
 *  index-assigned palette hue. Always returns `{hex, name}`. */
export function shipColour(ship, index) {
  if (ship && ship.colour) {
    if (typeof ship.colour === 'string') {
      const found = PALETTE.find((p) => p.hex.toLowerCase() === ship.colour.toLowerCase());
      return found || { hex: ship.colour, name: ship.colourName || 'custom' };
    }
    if (ship.colour.hex) return ship.colour;
  }
  return assignColour(index || 0);
}

/** The always-shown text label for a hue — the "text twin" that makes the card
 *  legible without colour. Prefer the callsign; the colour name is the fallback aid. */
export function textTwin(callsign, colour) {
  const name = colour && colour.name ? colour.name : '';
  return name ? `${callsign} (${name})` : String(callsign || '');
}
