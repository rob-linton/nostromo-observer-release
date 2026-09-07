#!/usr/bin/env node
// bin/check-quick-key-row-armed.mjs — guard S10: the SHIP drill-in CONTROL area carries the
// bridge's QUICK-KEY ROW (one raw char into the pty, no Enter), armed-gated.
//
// WHY THIS EXISTS. S10 (the quick-key row 1-9/y/n the original bridge had) shipped into the
// console in #343 — markup in buildControlPanel's `#drillcontrol` template, LCARS CSS, an
// arm gate, and a `send(char,false)` handler. But the ONLY thing guarding it was a clause
// buried inside bin/flagbridge-gate.mjs, which needs Chrome + a populated render to run. A
// heavyweight gate that must be driven is not a tripwire a commit hits; a source regression
// (someone edits the control template and drops the row) would sail past every fast check.
// This is that fast tripwire: it reads the CONSOLE SOURCE and fails in milliseconds if the
// armed quick-key row is gone or ungated. Complements the gate, does not duplicate it.
//
// It asserts FOUR properties, each a distinct way S10 could silently rot:
//   1. PRESENT   — buildControlPanel's template emits `class="qk-row"` with `.qk[data-char]`
//                  buttons covering at least 1-9, y, n.
//   2. RIGHT REGION — the row lives in the SHIP drill-in control panel (buildControlPanel /
//                  `#drillcontrol`), NOT the header cluster and NOT the SIMPLE view.
//   3. ARM-GATED — the buttons start `disabled` in the template AND refreshArm sets
//                  `b.disabled = !armed` over qkBtns, so they only enable when control is armed.
//   4. RAW KEY   — the handler sends each `data-char` with press_enter=false (a real keypress
//                  for a picker), never a submitted line.
// Plus the LCARS style hook (`[data-theme="lcars"] .qk`) exists in index.html.
//
// RED-PROVABLE BY MUTATION. `--self-test` copies the two files, deletes the qk-row template
// (and, separately, the arm gate), and asserts THIS check goes non-zero on each mutation and
// zero on the pristine copy. A check that cannot go red is worth nothing; this proves it can.
//
// Exit: 0 all four hold · 1 a property is missing (regression) · 2 CHECK_BROKEN (can't read).
import { readFileSync, writeFileSync, mkdtempSync, rmSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { fileURLToPath } from 'node:url';

const HERE = fileURLToPath(new URL('.', import.meta.url));
const REPO = join(HERE, '..');
const APP = join(REPO, 'flagbridge/viewer/assets/app.js');
const HTML = join(REPO, 'flagbridge/viewer/index.html');

const WANT_CHARS = ['1', '2', '3', '4', '5', '6', '7', '8', '9', 'y', 'n'];

// Extract the buildControlPanel(...) function body — the SHIP drill-in control template lives
// only here, so finding the row here (not anywhere in the file) is what proves REGION.
function controlPanelBody(app) {
  const m = app.indexOf('function buildControlPanel(');
  if (m < 0) return null;
  // walk to the next top-level `function ` at column 0 (the next declaration)
  const rest = app.slice(m + 1);
  const next = rest.search(/\nfunction [A-Za-z]/);
  return next < 0 ? app.slice(m) : app.slice(m, m + 1 + next);
}

function evaluate(app, html) {
  const problems = [];
  const body = controlPanelBody(app);
  if (body == null) return { broken: 'buildControlPanel() not found in app.js — the SHIP drill-in control area moved or was renamed' };

  // 1 + 2: the qk-row is emitted INSIDE buildControlPanel's template
  const hasRow = /class="qk-row"/.test(body);
  if (!hasRow) problems.push('no `class="qk-row"` in buildControlPanel — the quick-key row is absent from the SHIP drill-in control area (S10 regressed)');

  // the data-char set the template emits (from the literal array it maps over, or inline buttons)
  const emittedChars = new Set();
  // inline: data-char="X"
  for (const mm of body.matchAll(/data-char="([^"]*)"/g)) emittedChars.add(mm[1]);
  // array form: ['1','2',...,'y','n'].map(ch => `... data-char="${ch}" ...`)
  const arr = body.match(/\[((?:\s*'[^']*'\s*,?)+)\][^\n]*\.map\(\(?ch\)?\s*=>/);
  if (arr) for (const mm of arr[1].matchAll(/'([^']*)'/g)) emittedChars.add(mm[1]);
  const missing = WANT_CHARS.filter((c) => !emittedChars.has(c));
  if (hasRow && missing.length) problems.push(`quick-key row is missing chars: ${missing.join(',')} (have: ${[...emittedChars].join(',') || 'none'})`);

  // 3: arm-gated — template buttons start disabled AND refreshArm disables qkBtns when unarmed
  const templDisabled = /class="qk"[^>]*\bdisabled\b/.test(body) || /\bdisabled\b[^>]*class="qk"/.test(body);
  if (hasRow && !templDisabled) problems.push('the `.qk` buttons are not `disabled` in the template — they would be live before control is armed');
  const gate = /for \(const b of qkBtns\)\s*b\.disabled\s*=\s*!armed/.test(app);
  if (!gate) problems.push('no `for (const b of qkBtns) b.disabled = !armed` — the quick keys are not re-gated to the arm state on refresh');
  const defQk = /const qkBtns\s*=\s*\[\.\.\.el\.querySelectorAll\('\.qk'\)\]/.test(app);
  if (!defQk) problems.push('`qkBtns` is not collected from `.qk` in the control panel — the gate/handler bind to nothing');

  // 4: raw keystroke — the handler sends data-char with press_enter FALSE
  const handler = /for \(const b of qkBtns\)\s*b\.addEventListener\('click',\s*\(\)\s*=>\s*send\(b\.dataset\.char,\s*false\)\)/.test(app);
  if (!handler) problems.push('no `qkBtns … send(b.dataset.char, false)` handler — a quick key must send ONE raw char with NO Enter (a real keypress, not a submitted line)');

  // style hook (LCARS)
  if (!/\.qk-row\s*\{/.test(html)) problems.push('index.html has no `.qk-row` layout rule');
  if (!/\[data-theme="lcars"\]\s*\.qk\s*\{/.test(html)) problems.push('index.html has no `[data-theme="lcars"] .qk` style — the row is not styled to the LCARS mockup');

  return { problems, emittedChars: [...emittedChars] };
}

function runOnFiles(appPath, htmlPath) {
  let app, html;
  try { app = readFileSync(appPath, 'utf8'); html = readFileSync(htmlPath, 'utf8'); }
  catch (e) { return { code: 2, msg: `CHECK_BROKEN: cannot read source (${e.message})` }; }
  const r = evaluate(app, html);
  if (r.broken) return { code: 2, msg: `CHECK_BROKEN: ${r.broken}` };
  if (r.problems.length) return { code: 1, msg: 'FAIL:\n  - ' + r.problems.join('\n  - ') };
  return { code: 0, msg: `PASS: armed quick-key row present in the SHIP drill-in control area — chars ${r.emittedChars.filter((c)=>WANT_CHARS.includes(c)).join(',')} (+ ${r.emittedChars.filter((c)=>!WANT_CHARS.includes(c)).length} extra), arm-gated, sends raw (no Enter), LCARS-styled` };
}

// ---- self-test: prove the check goes RED when the row / gate is removed -------------------
if (process.argv.includes('--self-test')) {
  const app = readFileSync(APP, 'utf8');
  const html = readFileSync(HTML, 'utf8');
  const dir = mkdtempSync(join(tmpdir(), 'qk-selftest-'));
  let arms = 0, fails = 0;
  const ok = (label, got, want) => { arms++; if (got === want) console.log(`  ok   ${label} (exit ${got})`); else { console.log(`  BAD  ${label}: exit ${got}, want ${want}`); fails++; } };
  const write = (a, h) => { writeFileSync(join(dir, 'app.js'), a); writeFileSync(join(dir, 'index.html'), h); };

  // pristine copy → GREEN
  write(app, html);
  ok('pristine copy passes', runOnFiles(join(dir, 'app.js'), join(dir, 'index.html')).code, 0);

  // mutation 1: delete the qk-row template span from buildControlPanel → FAIL
  const body = controlPanelBody(app);
  const rowStart = body.indexOf('`<span class="qk-row"');
  const rowEnd = body.indexOf('`<span id="ctlnote">');
  let appNoRow = app;
  if (rowStart >= 0 && rowEnd > rowStart) {
    const slice = body.slice(rowStart, rowEnd);
    // confirm the mutation actually changes the bytes before trusting the RED
    if (!app.includes(slice)) { console.log('  BAD  mutation-1 slice not found in app.js'); fails++; arms++; }
    else { appNoRow = app.replace(slice, ''); write(appNoRow, html); ok('deleting the qk-row template FAILS', runOnFiles(join(dir, 'app.js'), join(dir, 'index.html')).code, 1); }
  } else { console.log('  BAD  could not locate qk-row template span for mutation-1'); fails++; arms++; }

  // mutation 2: neuter the arm gate → FAIL
  const gated = 'for (const b of qkBtns) b.disabled = !armed';
  if (app.includes(gated)) { write(app.replace(gated, 'for (const b of qkBtns) b.disabled = false /*mut*/'), html); ok('removing the arm gate FAILS', runOnFiles(join(dir, 'app.js'), join(dir, 'index.html')).code, 1); }
  else { console.log('  BAD  arm-gate string not found for mutation-2'); fails++; arms++; }

  // mutation 3: strip LCARS style → FAIL
  const style = html.match(/\[data-theme="lcars"\]\s*\.qk\s*\{[^}]*\}/);
  if (style) { write(app, html.replace(style[0], '')); ok('removing the LCARS .qk style FAILS', runOnFiles(join(dir, 'app.js'), join(dir, 'index.html')).code, 1); }
  else { console.log('  BAD  LCARS .qk style not found for mutation-3'); fails++; arms++; }

  rmSync(dir, { recursive: true, force: true });
  console.log(`self-test: ${arms} arms, ${fails} failed`);
  process.exit(arms >= 4 && fails === 0 ? 0 : 1);
}

const r = runOnFiles(APP, HTML);
console.log(r.msg);
process.exit(r.code);
