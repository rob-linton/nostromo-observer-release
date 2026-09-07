#!/usr/bin/env node
if (typeof process !== "undefined" && process.env.NOSTROMO_LIVE_OPT_IN !== "1") {
  throw new Error("This helper can affect a running system. Review it in an isolated test account before setting NOSTROMO_LIVE_OPT_IN=1.");
}

// bin/flagbridge-fitcheck-selftest.mjs — grades the scan that bin/check-bridge-fits-window.sh
// now depends on, against BOUNDED fixtures, so the check is proven two-sided without a console.
//
// WHY THIS EXISTS
//   The check it grades replaced four static CSS greps that reported PASS while the operator
//   was scrolling the deployed console. A replacement that can only ever go red would be no
//   better: "it fails on today's console" is not evidence that it can distinguish a page that
//   fits from one that does not. These fixtures are the other half of that proof.
//
//   It imports `scrollerScan` and `STRUCTURAL` from the measurer rather than restating them,
//   so it grades the shipped scan and cannot drift from it.
//
// THE FOURTH ARM IS THE ONE THAT MATTERS MOST
//   `log_region_is_not_a_shell_defect` pins the correction that a terminal feed and a bus log
//   scroll BY DESIGN. The first cut of this check flagged them and went red at 10605px on a
//   log while the real finding (main.workspace, 2545px) sat third in the list. A check that is
//   RED FOR THE WRONG REASON is worse than a false green, because a failure is trusted.
//
// Usage: node bin/flagbridge-fitcheck-selftest.mjs   (exit 0 = all arms passed)
import { spawn } from 'node:child_process';
import { mkdtempSync, rmSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';

import { STRUCTURAL, scrollerScan } from './flagbridge-page-fit-measure.mjs';

const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
const VIEW = 900;

// A shell region 400px tall. `fits` puts 300px inside it; `overflows` puts 1400px inside it,
// i.e. exactly 1000px of content the operator would have to scroll to reach.
const page = (inner) => `<!doctype html><html><head><meta charset="utf-8"><style>
  html,body{margin:0;height:100dvh}
  main.workspace{height:400px;overflow-y:auto}
  .fb{height:120px;overflow-y:auto}
</style></head><body>${inner}</body></html>`;
const FIXTURES = {
  fits: page('<main class="workspace"><div style="height:300px"></div></main>'),
  overflows: page('<main class="workspace"><div style="height:1400px"></div></main>'),
  // No shell region at all: the scan's subject set is EMPTY, which must be reported as
  // present=0 so the caller can fail loudly instead of reporting "no offenders".
  nostructure: page('<div class="fb"><div style="height:900px"></div></div>'),
  // A shell region that fits, beside an append-only log that does not. The log must NOT be
  // counted as a shell defect.
  log_only: page('<main class="workspace"><div style="height:100px"></div>' +
    '<div class="fb"><div style="height:2000px"></div></div></main>'),
};

let fails = 0;
const t = (label, got, want) => {
  const ok = JSON.stringify(got) === JSON.stringify(want);
  if (!ok) fails++;
  console.log(`  ${ok ? 'ok  ' : 'FAIL'} ${label.padEnd(52)} got=${JSON.stringify(got)} want=${JSON.stringify(want)}`);
};

const dir = mkdtempSync(join(tmpdir(), 'fitcheck-selftest-'));
for (const [name, html] of Object.entries(FIXTURES)) writeFileSync(join(dir, `${name}.html`), html);

const udd = mkdtempSync(join(tmpdir(), 'fitcheck-chrome-'));
const port = 9200 + (process.pid % 700);
const chrome = spawn(process.env.FLAGBRIDGE_GATE_CHROME || 'google-chrome', [
  '--headless=new', `--remote-debugging-port=${port}`, '--no-first-run', '--no-default-browser-check',
  `--user-data-dir=${udd}`, '--disable-gpu', '--disable-dev-shm-usage', '--hide-scrollbars',
  `--window-size=${VIEW},${VIEW}`, 'about:blank',
], { stdio: ['ignore', 'ignore', 'pipe'] });
let err = '';
chrome.stderr.on('data', (d) => (err += d.toString()));
const done = (code) => {
  try { chrome.kill('SIGKILL'); } catch { /* gone */ }
  for (const d of [dir, udd]) { try { rmSync(d, { recursive: true, force: true }); } catch { /* best effort */ } }
  process.exit(code);
};

let wsUrl = null;
for (let i = 0; i < 100 && !wsUrl; i++) {
  try {
    const r = await fetch(`http://127.0.0.1:${port}/json/version`);
    if (r.ok) wsUrl = (await r.json()).webSocketDebuggerUrl;
  } catch { /* not up yet */ }
  if (!wsUrl) await sleep(150);
}
if (!wsUrl) {
  // Not a pass: the arms did not run. Same rule the check itself follows.
  console.log(`NOT MEASURED: chrome did not expose DevTools on ${port}: ${err.slice(-200)}`);
  done(2);
}

const ws = new WebSocket(wsUrl);
await new Promise((res) => { ws.onopen = res; });
let id = 0;
const pending = new Map();
ws.onmessage = (ev) => {
  const m = JSON.parse(ev.data);
  if (m.id && pending.has(m.id)) {
    const { res, rej } = pending.get(m.id);
    pending.delete(m.id);
    m.error ? rej(new Error(m.error.message)) : res(m.result);
  }
};
const send = (method, params = {}, sessionId) => new Promise((res, rej) => {
  const i = ++id;
  pending.set(i, { res, rej });
  ws.send(JSON.stringify(sessionId ? { id: i, method, params, sessionId } : { id: i, method, params }));
});

const { targetId } = await send('Target.createTarget', { url: 'about:blank' });
const { sessionId } = await send('Target.attachToTarget', { targetId, flatten: true });
await send('Page.enable', {}, sessionId);
await send('Runtime.enable', {}, sessionId);
await send('Emulation.setDeviceMetricsOverride', { width: VIEW, height: VIEW, deviceScaleFactor: 1, mobile: false }, sessionId);

const scanOf = async (name) => {
  const url = `file://${join(dir, `${name}.html`)}`;
  await send('Page.navigate', { url }, sessionId);
  for (let i = 0; i < 60; i++) {
    const r = await send('Runtime.evaluate', {
      expression: `document.readyState === "complete" && location.href === ${JSON.stringify(url)}`,
      returnByValue: true,
    }, sessionId);
    if (r.result && r.result.value === true) break;
    await sleep(100);
  }
  await sleep(120);
  const r = await send('Runtime.evaluate', { expression: scrollerScan(STRUCTURAL), returnByValue: true }, sessionId);
  if (r.exceptionDetails) throw new Error(r.exceptionDetails.text || 'scan threw in-page');
  return r.result.value;
};

console.log(`fit-check scan, graded against bounded fixtures at ${VIEW}x${VIEW}:`);

const fits = await scanOf('fits');
t('a shell region with room to spare -> no offender', fits.structural.length, 0);
t('  ...and its subject set was non-empty', fits.present > 0, true);

const over = await scanOf('overflows');
t('a shell region 1000px over -> exactly one offender', over.structural.length, 1);
t('  ...and the number is the hidden content', over.structural[0] ? over.structural[0].over : null, 1000);
t('  ...and it names the region', over.structural[0] ? over.structural[0].sel : null, 'main.workspace');

const none = await scanOf('nostructure');
t('no shell region present -> present=0, NOT a clean pass', none.present, 0);

const logOnly = await scanOf('log_only');
t('an append-only log over by 1880 is NOT a shell defect', logOnly.structural.length, 0);
t('  ...but it is still reported, never dropped', logOnly.other.some((o) => o.over === 1880), true);

console.log(fails ? `FIT-CHECK SELFTEST: ${fails} arm(s) FAILED` : 'FIT-CHECK SELFTEST: all arms passed');
done(fails ? 1 : 0);
