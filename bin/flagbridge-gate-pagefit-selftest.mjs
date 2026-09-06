#!/usr/bin/env node
if (typeof process !== "undefined" && process.env.NOSTROMO_LIVE_OPT_IN !== "1") {
  throw new Error("This helper can affect a running system. Review it in an isolated test account before setting NOSTROMO_LIVE_OPT_IN=1.");
}

// Pins `page_fits_viewport` in bin/flagbridge-gate.mjs.
//
// WHY. The gate rendered the exact frame the operator reported as broken —
// after-900-empty-lcars.png, VERIFY on the bottom edge, FLEET INBOX and FLEET LINK
// entirely below the fold — and printed `ok`. Every overflow measurement in that
// file is about clipping WITHIN an element; none asked whether the PAGE fits the
// window, so the instrument built to catch layout defects could not see this one.
//
// It evaluates the SHIPPED bytes of overflowChecks rather than a copy, so the test
// cannot drift from the function it grades. A full gate run needs Chrome and a
// spawned console; this needs neither, so the verdict logic stays pinned even where
// the browser is unavailable.
//
// Usage: node bin/flagbridge-gate-pagefit-selftest.mjs   (exit 0 = pass)
import { readFileSync } from 'node:fs';
const src = readFileSync('bin/flagbridge-gate.mjs', 'utf8');
// Extract the SHIPPED overflowChecks bytes and evaluate them, so this grades the
// file rather than a copy of it.
const i = src.indexOf('function overflowChecks(');
if (i < 0) { console.log('FAIL: overflowChecks not found'); process.exit(1); }
let depth = 0, j = src.indexOf('{', i), end = -1;
for (let k = j; k < src.length; k++) {
  if (src[k] === '{') depth++;
  else if (src[k] === '}') { depth--; if (depth === 0) { end = k + 1; break; } }
}
const fn = eval('(' + src.slice(i, end).replace(/^function overflowChecks/, 'function') + ')');
const base = { counts:{clipped:0,ellipsized_no_title:0,overrun:0,overlap:0,rail_tight:0},
               offenders:[], scanned:10, sweep_h:null, min_font_px:14, min_font_el:'x',
               selftest:true, regions:{wall:1,inbox:1,dock:1} };
const get = (o) => (fn({...base, ...o}, 1680, 'console', 'lcars', 'empty')
                    .find(c => c.id.endsWith('page_fits_viewport')));
let fails = 0;
const t = (label, got, want) => { const ok = got === want;
  if (!ok) fails++; console.log(`  ${ok?'ok  ':'FAIL'} ${label.padEnd(56)} got=${got} want=${want}`); };

t('fits exactly (1050 vs 1050) -> pass',      get({page_fit:{page_h:1050,ih:1050,over:0}}).pass, true);
t('1px sub-pixel slack -> pass',              get({page_fit:{page_h:1051,ih:1050,over:1}}).pass, true);
t('2px over -> FAIL (no comfort allowance)',  get({page_fit:{page_h:1052,ih:1050,over:2}}).pass, false);
t('the real 900px frame (274px) -> FAIL',     get({page_fit:{page_h:1324,ih:1050,over:274}}).pass, false);
t('measurement ABSENT -> FAIL, not skipped',  get({page_fit:undefined}).pass, false);
const d = get({page_fit:{page_h:1324,ih:1050,over:274}}).detail;
t('detail carries scrollHeight',              d.includes('scrollHeight=1324'), true);
t('detail carries innerHeight',               d.includes('innerHeight=1050'), true);
t('detail carries the overflow amount',       d.includes('overflow=274px'), true);
console.log(fails ? `PAGE-FIT UNIT: ${fails} FAILED` : 'PAGE-FIT UNIT: all arms passed');
process.exit(fails ? 1 : 0);
