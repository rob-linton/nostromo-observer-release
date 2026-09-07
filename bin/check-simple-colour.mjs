#!/usr/bin/env node
// bin/check-simple-colour.mjs — OP-5.13: the SIMPLE tiles render terminal TEXT IN COLOUR (like
// Claude Code), not monochrome. Root-caused (DIRECTIVE #2): the per-pane ws carries RAW ANSI bytes
// (nothing strips them server-side — that is why the SHIP drill-in xterm already shows colour); the
// SIMPLE `<pre>` used to `stripAnsi` them to a monochrome `textContent`. The fix renders the tail
// through `ansiRenderTail` (SGR foreground colour + bold → HTML spans), wired into flushSimple.
//
// This lifts `ansiRenderTail` out of app.js and PROVES it, plus asserts flushSimple actually wires
// it into the tile — so a regression that reverts to stripAnsi/textContent goes RED. A pure unit
// check (no browser): fast, deterministic, and RED-provable against the pre-fix app.js
// (`--src <path>` targets an arbitrary app.js, e.g. `git show <sha>:…` written to a temp file).
import { existsSync, readFileSync } from 'node:fs';
import { dirname, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';

const HERE = dirname(fileURLToPath(import.meta.url));
const argv = process.argv.slice(2);
const argOf = (flag, dflt) => { const i = argv.indexOf(flag); return i >= 0 && argv[i + 1] ? argv[i + 1] : dflt; };
const APP = resolve(argOf('--src', resolve(HERE, '../flagbridge/viewer/assets/app.js')));

function notMeasured(msg) { console.log(`NOT MEASURED: ${msg}`); console.log('A colour path that was not measured is not proof.'); process.exit(2); }
function fail(msg, extra) { for (const e of extra || []) console.log(`  ✗ ${e}`); console.log(`SIMPLE COLOUR: FAIL — ${msg}`); process.exit(1); }

if (!existsSync(APP)) notMeasured(`${APP} absent`);
const src = readFileSync(APP, 'utf8');

// THE WIRING IS PART OF THE PROPERTY. If flushSimple no longer feeds the tile through ansiRenderTail
// (e.g. it reverted to `textContent = stripAnsi(...)`), the tiles are monochrome regardless of what
// any helper can do — that is a genuine FAIL of the operator's ask, not an inability to measure.
if (!/st\.pre\.innerHTML = ansiRenderTail\(/.test(src)) {
  fail('flushSimple does not wire ansiRenderTail into the tile — the SIMPLE tiles render monochrome (the pre-fix stripAnsi/textContent path).');
}
if (/st\.pre\.textContent = .*stripAnsi/.test(src)) {
  fail('flushSimple still sets textContent from stripAnsi — colour is stripped before it reaches the DOM.');
}

// Lift the colour renderer region (ANSI16 → ansi256 → escHtml → ansiRenderTail, contiguous) and eval.
const a = src.indexOf('const ANSI16 = [');
if (a < 0) fail('the colour renderer (const ANSI16) is absent — the SIMPLE tiles cannot render colour.');
const fnStart = src.indexOf('function ansiRenderTail(', a);
if (fnStart < 0) fail('function ansiRenderTail is absent — the SIMPLE tiles cannot render colour.');
let depth = 0, end = -1;
for (let k = src.indexOf('{', fnStart); k < src.length; k++) { if (src[k] === '{') depth++; else if (src[k] === '}') { if (--depth === 0) { end = k + 1; break; } } }
if (end < 0) notMeasured('could not brace-match ansiRenderTail');
let ansiRenderTail;
try { ansiRenderTail = new Function(src.slice(a, end) + '\nreturn ansiRenderTail;')(); } catch (e) { notMeasured(`the colour-renderer region did not eval: ${e.message}`); }

const E = '\x1b';
const cases = [
  { name: 'SGR-16 red', s: `${E}[31mDANGER${E}[0m`, wantColour: true },
  { name: 'SGR-16 bright', s: `${E}[91mbright${E}[0m`, wantColour: true },
  { name: 'bold+green', s: `${E}[1m${E}[32mok${E}[0m done`, wantColour: true, wantBold: true },
  { name: '256-colour', s: `${E}[38;5;208morange${E}[0m`, wantColour: true },
  { name: 'truecolor', s: `${E}[38;2;120;200;255mtc${E}[0m`, wantColour: true },
];
const fails = [];
const colourSpan = /<span style="[^"]*color:[^"]*">/;

// non-vacuity: the sample set is non-empty and the renderer must produce output for each.
if (cases.length < 3) notMeasured('too few ANSI samples to be a meaningful proof');

for (const c of cases) {
  const html = ansiRenderTail(c.s, 100);
  if (c.wantColour && !colourSpan.test(html)) fails.push(`${c.name}: produced no colour span — ${JSON.stringify(html)}`);
  if (c.wantBold && !/font-weight:700/.test(html)) fails.push(`${c.name}: bold (SGR 1) not rendered — ${JSON.stringify(html)}`);
  // the escape bytes themselves must be consumed, never leaked as text
  if (html.includes(E) || /\[(?:3\d|9\d|38;|0)m/.test(html)) fails.push(`${c.name}: a raw ANSI escape leaked into the output — ${JSON.stringify(html)}`);
}

// HTML in the terminal text must be escaped (no injection through the colour renderer)
const inj = ansiRenderTail(`${E}[31m<script>alert(1)</script>${E}[0m`, 100);
if (inj.includes('<script>')) fails.push(`unescaped HTML leaked (XSS): ${JSON.stringify(inj)}`);

// plain text (no ANSI) must produce NO colour span — colour must come FROM the ANSI, which is the
// property that separates this from stripAnsi/textContent (that produced monochrome with zero spans).
const plain = ansiRenderTail('just plain text\nsecond line', 100);
if (/<span/.test(plain)) fails.push(`plain (no-ANSI) text produced spans unexpectedly: ${JSON.stringify(plain)}`);

// tail semantics preserved: only the last n lines survive (the glance shows the newest lines)
const many = ansiRenderTail(Array.from({ length: 10 }, (_, i) => `line${i}`).join('\n'), 3);
if (many.split('\n').length !== 3 || !many.endsWith('line9')) fails.push(`tail(n) semantics broken: ${JSON.stringify(many)}`);

if (fails.length) fail(fails[0], fails);
console.log(`SIMPLE COLOUR: ansiRenderTail renders ${cases.length} ANSI samples (SGR 16/bright/256/truecolor + bold) as colour spans, consumes the escapes, escapes HTML, leaves plain text uncoloured, preserves tail(n), and flushSimple wires it into the tile. app.js=${APP}`);
process.exit(0);
