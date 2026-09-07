#!/usr/bin/env node
if (typeof process !== "undefined" && process.env.NOSTROMO_LIVE_OPT_IN !== "1") {
  throw new Error("This helper can affect a running system. Review it in an isolated test account before setting NOSTROMO_LIVE_OPT_IN=1.");
}

// bin/flagbridge-design-render.mjs — cut the DESIGN-side render + measure the font tokens
// that PR #467 claims, from a console spawned OUT OF THIS TREE.
//
// WHY THIS EXISTS, separately from flagbridge-gate.mjs:
//   The gate renders the BUILT surface (login-*.png, after-*.png) and records the commit it
//   was cut from in verdict.json. It renders nothing of the DESIGN, and it asserts nothing
//   about font-family — the whole property #467 changed. I16 `visual-signoff` wants a
//   design/production PAIR on disk, hashed; DIRECTIVE #2 wants the font claim proven from a
//   real computed style rather than a grep of the stylesheet. This script produces both.
//
// It NEVER touches the live console on :8930, and it never uses `python3 -m http.server`
// (no backend => POST /login returns 501, which a login page cannot tell from a rejection).
// It spawns a private nostromo-flagbridge on an ephemeral loopback port with its own
// NOSTROMO_REVIEW_FLAGBRIDGE_DIR, exactly as the gate's oracle does.
//
// Usage: node bin/flagbridge-design-render.mjs <outDir>

import { spawn } from 'node:child_process';
import { execFileSync } from 'node:child_process';
import { mkdirSync, mkdtempSync, writeFileSync, rmSync } from 'node:fs';
import { createServer } from 'node:net';
import { tmpdir } from 'node:os';
import { dirname, join, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';

import { spawnTreeConsole } from './flagbridge-inbox-oracle.mjs';

const HERE = dirname(fileURLToPath(import.meta.url));
const REPO = resolve(HERE, '..');
const MOCKUP = resolve(REPO, 'PLANS/nostromo-flag-bridge/design/flag-bridge-console-lcars-mockup.html');
const OUT = resolve(process.argv[2] || join(REPO, 'reports', 'orchestrator', 'design-render'));
// Widths come from the caller so the DESIGN can be cut at exactly the widths the production
// render used. A pair rendered at different widths is not a comparison.
const WIDTHS = (process.argv[3] || '1680,900').split(',').map((s) => parseInt(s.trim(), 10)).filter(Boolean);
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

async function freePort() {
  return new Promise((res, rej) => {
    const s = createServer();
    s.listen(0, '127.0.0.1', () => { const { port } = s.address(); s.close(() => res(port)); });
    s.on('error', rej);
  });
}

/** Minimal CDP client — one flat session over the browser endpoint's page target. */
class CDP {
  constructor(ws) { this.ws = ws; this.id = 0; this.pending = new Map(); this.handlers = new Map(); }
  static async connect(url) {
    const ws = new WebSocket(url);
    await new Promise((res, rej) => { ws.onopen = res; ws.onerror = (e) => rej(new Error(`ws: ${e.message || e}`)); });
    const c = new CDP(ws);
    ws.onmessage = (ev) => {
      const m = JSON.parse(ev.data);
      if (m.id && c.pending.has(m.id)) {
        const { resolve: rs, reject: rj } = c.pending.get(m.id);
        c.pending.delete(m.id);
        m.error ? rj(new Error(`${m.error.message} (${m.method || ''})`)) : rs(m.result);
      } else if (m.method) {
        for (const fn of c.handlers.get(m.method) || []) fn(m.params);
      }
    };
    return c;
  }
  send(method, params = {}, sessionId) {
    const id = ++this.id;
    return new Promise((res, rej) => {
      this.pending.set(id, { resolve: res, reject: rej });
      this.ws.send(JSON.stringify(sessionId ? { id, method, params, sessionId } : { id, method, params }));
    });
  }
  close() { try { this.ws.close(); } catch { /* ignore */ } }
}

async function main() {
  mkdirSync(OUT, { recursive: true });
  const commit = execFileSync('git', ['-C', REPO, 'rev-parse', 'HEAD'], { encoding: 'utf8' }).trim();
  const shortCommit = commit.slice(0, 7);

  // FLAGBRIDGE_BIN lets the caller render the DEPLOYED binary (a release build serves its
  // EMBEDDED viewer) rather than this tree's debug build (which serves viewer/ from disk).
  // A render labelled "production" that was cut from a debug console is not production.
  const con = await spawnTreeConsole(process.env.FLAGBRIDGE_BIN || undefined);
  const port = await freePort();
  const udd = mkdtempSync(join(tmpdir(), 'design-render-chrome-'));
  const chrome = spawn('google-chrome', [
    '--headless=new', `--remote-debugging-port=${port}`, '--no-first-run',
    '--no-default-browser-check', `--user-data-dir=${udd}`, '--disable-gpu',
    '--disable-dev-shm-usage', '--hide-scrollbars', '--window-size=1680,1050',
    '--allow-file-access-from-files', 'about:blank',
  ], { stdio: ['ignore', 'ignore', 'pipe'] });
  let stderr = '';
  chrome.stderr.on('data', (d) => (stderr += d.toString()));

  let wsUrl = null;
  const deadline = Date.now() + 20000;
  while (Date.now() < deadline && !wsUrl) {
    try {
      const r = await fetch(`http://127.0.0.1:${port}/json/version`);
      if (r.ok) wsUrl = (await r.json()).webSocketDebuggerUrl;
    } catch { /* not up */ }
    if (!wsUrl) await sleep(150);
  }
  if (!wsUrl) throw new Error(`chrome did not expose DevTools\n${stderr.slice(-600)}`);

  const cdp = await CDP.connect(wsUrl);
  const { targetId } = await cdp.send('Target.createTarget', { url: 'about:blank' });
  const { sessionId } = await cdp.send('Target.attachToTarget', { targetId, flatten: true });
  await cdp.send('Page.enable', {}, sessionId);
  await cdp.send('Runtime.enable', {}, sessionId);

  const emulate = (w, h) => cdp.send('Emulation.setDeviceMetricsOverride',
    { width: w, height: h, deviceScaleFactor: 1, mobile: false }, sessionId);

  const goto = async (url) => {
    await cdp.send('Page.navigate', { url }, sessionId);
    // The mockup pulls webfonts over the network; wait for document.fonts to settle so a
    // fallback face can never be captured and then compared as if it were the design.
    for (let i = 0; i < 60; i++) {
      const r = await cdp.send('Runtime.evaluate', {
        expression: 'document.readyState === "complete" && document.fonts.status === "loaded"',
        returnByValue: true,
      }, sessionId);
      if (r.result && r.result.value === true) break;
      await sleep(250);
    }
    await sleep(400);
  };

  const shot = async (file) => {
    const { data } = await cdp.send('Page.captureScreenshot', { format: 'png' }, sessionId);
    writeFileSync(join(OUT, file), Buffer.from(data, 'base64'));
    return file;
  };

  const evaluate = async (expr) => {
    const r = await cdp.send('Runtime.evaluate', { expression: expr, returnByValue: true, awaitPromise: true }, sessionId);
    if (r.exceptionDetails) throw new Error(`in-page: ${r.exceptionDetails.text}`);
    return r.result.value;
  };

  const record = { commit, short_commit: shortCommit, generated_at: new Date().toISOString(), console_base: con.base, images: [], fonts: {} };

  // ---- DESIGN: the LCARS console mockup, the design of record ---------------------------
  for (const w of WIDTHS) {
    const h = 1050;
    await emulate(w, h);
    await goto(`file://${MOCKUP}`);
    record.images.push({ file: await shot(`design-mockup-${w}-lcars.png`), what: `LCARS console mockup at ${w}x${h}`, source: MOCKUP.replace(REPO + '/', '') });
  }
  record.fonts.mockup = await evaluate(`(() => {
    const g = (sel) => { const el = document.querySelector(sel); return el ? getComputedStyle(el).fontFamily : null; };
    return { body: g('body'), code: g('code'), h1: g('h1') };
  })()`);

  // ---- PRODUCTION: /login out of THIS tree, and the console shell it must match ----------
  for (const [w, h] of [[900, 1050], [390, 844]]) {
    await emulate(w, h);
    await goto(`${con.base}/login`);
    record.images.push({ file: await shot(`prod-login-${w}-lcars.png`), what: `served /login at ${w}x${h}, tree console`, source: 'flagbridge/viewer/login.html' });
  }

  await emulate(1680, 1050);
  await goto(`${con.base}/login`);
  record.fonts.login = await evaluate(`(() => {
    const cs = (sel) => { const el = document.querySelector(sel); return el ? getComputedStyle(el).fontFamily : null; };
    return {
      theme: document.documentElement.getAttribute('data-theme'),
      body: cs('body'),
      hint_code: cs('.hint code'),
      declared_font_data: getComputedStyle(document.documentElement).getPropertyValue('--font-data').trim(),
      hardcoded_ui_monospace_decls: (document.documentElement.outerHTML.match(/font-family:\\s*ui-monospace/g) || []).length,
    };
  })()`);

  await goto(`${con.base}/index.html`);
  record.fonts.console = await evaluate(`(() => {
    const cs = (sel) => { const el = document.querySelector(sel); return el ? getComputedStyle(el).fontFamily : null; };
    return {
      theme: document.documentElement.getAttribute('data-theme'),
      body: cs('body'),
      declared_font_data: getComputedStyle(document.documentElement).getPropertyValue('--font-data').trim(),
    };
  })()`);

  writeFileSync(join(OUT, 'design-render.json'), JSON.stringify(record, null, 2));
  console.log(JSON.stringify(record, null, 2));

  cdp.close();
  try { chrome.kill('SIGKILL'); } catch { /* ignore */ }
  try { rmSync(udd, { recursive: true, force: true }); } catch { /* ignore */ }
  con.stop();
}

main().catch((e) => { console.error(`FAILED: ${e.stack || e.message}`); process.exit(1); });
