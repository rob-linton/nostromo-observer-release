// Every non-ASCII glyph the console RENDERS must be covered by a declared @font-face
// unicode-range, or the browser substitutes a system face mid-string — the "fonts still janky"
// the operator reported. #501/#516 shipped an icon webfont covering 12 codepoints; this proves
// the console actually renders MANY more symbols, and that the declared ranges now cover them.
//
// This is the check the operator asked for: enumerate the exact non-ASCII codepoints the served
// page renders, check each against every declared unicode-range, and FAIL on any that fall
// outside all of them. Run against fonts.css BEFORE this change it lists the 21 offenders; after,
// it is clean but for the one deliberate exception.
import test from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import { dirname, join } from 'node:path';

const here = dirname(fileURLToPath(import.meta.url));
const read = (p) => readFileSync(join(here, '..', p), 'utf8');

// U+1F512 🔒 is an EMOJI: the browser renders it via the OS emoji font by design (no text webfont
// carries colour emoji), so it is not the "janky text" defect and is a documented exception.
const EMOJI_EXCEPTION = new Set([0x1f512]);

function declaredRanges(css) {
  const ranges = [];
  for (const m of css.matchAll(/unicode-range:\s*([^;]+);/g)) {
    for (let tok of m[1].split(",")) {
      tok = tok.trim().toUpperCase().replace('U+', '');
      if (!tok) continue;
      if (tok.includes('-')) { const [lo, hi] = tok.split('-'); ranges.push([parseInt(lo, 16), parseInt(hi, 16)]); }
      else { const v = parseInt(tok, 16); ranges.push([v, v]); }
    }
  }
  return ranges;
}
const covered = (ranges, cp) => ranges.some(([lo, hi]) => cp >= lo && cp <= hi);

// strip comments so a glyph only in a comment is not counted as rendered
const stripHtml = (s) => s.replace(/<!--[\s\S]*?-->/g, '');
const stripJs = (s) => s.replace(/\/\*[\s\S]*?\*\//g, '').replace(/(^|[^:])\/\/[^\n]*/g, '$1');

function renderedNonAscii(sources) {
  const cps = new Map();
  for (const txt of sources) for (const ch of txt) {
    const cp = ch.codePointAt(0);
    if (cp > 0x7f) cps.set(cp, (cps.get(cp) || 0) + 1);
  }
  return cps;
}

test('every rendered non-ASCII glyph is covered by a declared @font-face unicode-range', () => {
  const ranges = declaredRanges(read('assets/fonts.css'));
  assert.ok(ranges.length >= 10, `non-vacuous: found ${ranges.length} declared ranges`);
  const cps = renderedNonAscii([stripHtml(read('index.html')), stripJs(read('assets/app.js'))]);
  assert.ok(cps.size >= 20, `non-vacuous: the console renders ${cps.size} distinct non-ASCII codepoints`);

  const uncovered = [];
  for (const cp of cps.keys()) {
    if (EMOJI_EXCEPTION.has(cp)) continue;
    if (!covered(ranges, cp)) uncovered.push(cp);
  }
  uncovered.sort((a, b) => a - b);
  const fmt = uncovered.map((c) => `U+${c.toString(16).toUpperCase().padStart(4, '0')}(${String.fromCodePoint(c)})`).join(' ');
  assert.equal(uncovered.length, 0,
    `these rendered glyphs fall outside every @font-face unicode-range → the browser substitutes a system face mid-string (janky): ${fmt}`);
});

test('the emoji exception is real and singular (documented, not a blanket skip)', () => {
  // guard the exception itself: if a NON-emoji ever gets added to EMOJI_EXCEPTION, or the emoji
  // stops being rendered, this fails so the escape hatch cannot quietly widen.
  const cps = renderedNonAscii([stripHtml(read('index.html')), stripJs(read('assets/app.js'))]);
  for (const cp of EMOJI_EXCEPTION) {
    assert.ok(cp >= 0x1f000, `the exception must be an emoji-plane codepoint, got U+${cp.toString(16)}`);
    assert.ok(cps.has(cp), `the exception U+${cp.toString(16)} must actually be rendered, else drop it`);
  }
});
