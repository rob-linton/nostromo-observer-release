// THE SILENT-SHIP CLOCK — how long a ship that has NEVER reported has been docked.
//
// The gap (worker-5, #389 → #396): a ship docked thirty seconds ago and one docked six hours
// ago that never spoke were IDENTICAL on the wall. Both read `LIVE`, because the LINK is
// genuinely fine — the console is reaching the ship, the ship is answering, it simply never
// streams a roster or a summary. `summary_age_ms` is null for such a ship (there is no
// summary to age) and `last_seen_ms` keeps advancing (the link is healthy), so neither
// existing age says anything. That is how a ship goes quiet and still looks fine, which is
// the mechanism behind a pending question sitting unnoticed for 47 minutes.
//
// #396 added `dock_age_ms` server-side. This turns it into something the wall can show.
//
// WHAT THIS IS NOT. It is elapsed-since-dock, NOT a freshness claim. Nothing here asserts
// anything about data the ship never sent. The wording says SILENT — the thing being
// measured is the absence of a report — and it is deliberately not the word `fresh`, which
// the card already uses for `summary_age_ms` and which must keep meaning "how old is the
// data I have". A silent ship has no data, so it has no freshness, and saying "fresh 6h"
// there would be exactly the confident-looking default OP-15 exists to prevent.
//
// Pure and DOM-free so it can be unit-tested without a browser.

/** One `/tick` cycle. A harness regenerates its MASTER_PLAN summary on that loop, so a ship
 *  that has said nothing for longer than one cycle has missed one — the first point at which
 *  silence stops being "still coming up" and starts being a fact about the ship. */
export const SILENT_WARN_MS = 10 * 60 * 1000;
/** One `/super-tick` cycle. Past this it has missed the hourly pass too. */
export const SILENT_CRIT_MS = 60 * 60 * 1000;

export const LEVEL = { NEW: 'new', WARN: 'warn', CRIT: 'crit', UNKNOWN: 'unknown' };

/**
 * @param {object} ship  a normalised card model: `{ identified, dockAgeMs }`
 * @returns {null | {level: string, age: number|null, label: string, title: string}}
 *   null when the ship HAS reported — a ship with a summary is not silent, and its
 *   dock age is not the interesting number about it.
 */
export function silenceOf(ship) {
  if (!ship || ship.identified !== false) return null;
  const ms = typeof ship.dockAgeMs === 'number' && Number.isFinite(ship.dockAgeMs) && ship.dockAgeMs >= 0 ? ship.dockAgeMs : null;
  // Docked, never spoke, and the console cannot even say for how long. Still worth saying
  // out loud: the alternative is a bare LIVE, which is the exact reassuring reading that
  // made a silent ship invisible. An unknown duration is not "no problem".
  if (ms === null) {
    return {
      level: LEVEL.UNKNOWN,
      age: null,
      label: 'silent',
      title: 'this ship has never reported a roster or a summary, and the console cannot tell how long it has been docked',
    };
  }
  const level = ms >= SILENT_CRIT_MS ? LEVEL.CRIT : ms >= SILENT_WARN_MS ? LEVEL.WARN : LEVEL.NEW;
  return {
    level,
    age: ms,
    label: 'silent',
    title:
      level === LEVEL.NEW
        ? 'docked recently and has not reported yet — this is normal while a harness comes up'
        : level === LEVEL.WARN
          ? 'docked longer than one /tick cycle and has still never reported a roster or a summary — the link is fine, the ship is not talking'
          : 'docked over an hour ago and has never reported anything — the link is fine, so this is the ship, not the connection',
  };
}
