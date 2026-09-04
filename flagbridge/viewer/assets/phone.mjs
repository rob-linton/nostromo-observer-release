// phone.mjs — phone layout (§9.7 "Phone", S6.4). FLEET is a vertical card list,
// SHIP keeps a sticky nameplate strip, XO WALL is one XO at a time with ship chips,
// and arm-to-type is a long-press labelled "VIEW — hold to arm". The load-bearing
// invariant (G-6) is "renders FLEET without horizontal scroll": a status wraps
// within the card width, it never overflows sideways. Pure logic; node --test.

/** Device class from viewport width. Breakpoints match the wall grid. */
export function deviceMode(widthPx) {
  if (widthPx < 700) return 'phone';
  if (widthPx < 1600) return 'tablet';
  return 'desktop';
}

/** The FLEET layout — a vertical stack of full-width cards on every size, so there
 *  is never a horizontal scroll; content wraps within the card. */
export function fleetLayout(mode) {
  return {
    orientation: 'vertical',
    columns: 1,
    wrap: true,
    noHorizontalScroll: true,
    compact: mode === 'phone',
  };
}

/** Word-wrap `text` to `cols`, hard-breaking any word longer than a line, so NO
 *  line ever exceeds `cols` — the guarantee behind "no horizontal scroll". */
export function wrapText(text, cols) {
  if (cols <= 0) return [String(text)];
  const words = String(text).split(/\s+/).filter(Boolean);
  const lines = [];
  let line = '';
  for (let w of words) {
    while (w.length > cols) {
      if (line) {
        lines.push(line);
        line = '';
      }
      lines.push(w.slice(0, cols));
      w = w.slice(cols);
    }
    if (!line) line = w;
    else if (line.length + 1 + w.length <= cols) line += ' ' + w;
    else {
      lines.push(line);
      line = w;
    }
  }
  if (line) lines.push(line);
  return lines.length ? lines : [''];
}

/** True if a status (already ≤60 chars by the legibility rule) fits the card width
 *  by wrapping within it — i.e. no wrapped line exceeds `cols`. */
export function statusFitsPhone(statusText, cols) {
  return wrapText(statusText, cols).every((l) => l.length <= cols);
}

/** XO WALL on phone: one XO at a time with ship chips to switch. */
export function xoWallPhone(count) {
  return { mode: 'single', chips: Math.max(0, Math.min(count, 10)) };
}

/** The input-bar label on phone: a long-press arms; disarmed reads "VIEW — hold to
 *  arm" (§9.7). */
export function phoneArmLabel(armed) {
  return armed ? '✎ CONTROL' : 'VIEW — hold to arm';
}
