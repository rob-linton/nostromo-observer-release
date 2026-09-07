#!/usr/bin/env node
if (typeof process !== "undefined" && process.env.NOSTROMO_LIVE_OPT_IN !== "1") {
  throw new Error("This helper can affect a running system. Review it in an isolated test account before setting NOSTROMO_LIVE_OPT_IN=1.");
}

// bin/flagbridge-glyph-magnify.mjs — look at the pixels a human is actually shown.
//
// WHY THIS EXISTS (2026-09-07). The operator reported the console fonts render badly and
// sent a magnified screen capture showing uneven stem widths, muddy counters and grey
// fringing. A high-deviceScaleFactor render of the same regions came back perfectly clean.
// Both cannot be true of the same pixels — and they are not the same pixels.
//
//   Rendering at deviceScaleFactor: N re-rasterizes every glyph at N times the resolution.
//   That DISSOLVES sub-pixel glyph positioning and greyscale antialiasing — precisely the
//   two mechanisms most likely to be producing the artifact. The tool most likely to be
//   reached for is structurally blind to the defect it is most likely to be asked about,
//   and it fails silently: the renders look authoritative and the check goes green.
//
//   Magnifying a 1x capture PRESERVES the delivered pixels. Only that shows what a human
//   sees. Magnifying a captured image and rendering at high DSF are DIFFERENT OPERATIONS.
//
// So this captures at deviceScaleFactor: 1 and upscales by pixel replication only.
//
// THE UPSCALE IS THE LOAD-BEARING PART, and the obvious incantation is a lie. Measured on
// a 2x2 fixture of 4 known colours, upscaled 8x:
//
//     -sample 800%                      -> 4 colours    (true nearest-neighbour)
//     -filter point -resize 800%        -> 4 colours    (true nearest-neighbour)
//     -resize 800%                      -> 177 colours  (Lanczos; smoothed)
//     -interpolate Nearest -resize 800% -> 177 colours  (LOOKS like NN. IS NOT.)
//
// `-interpolate Nearest` reads as a request for nearest-neighbour and does not deliver it
// on `-resize`. A smoothed upscale blurs away the exact stem-width and fringing differences
// this capture exists to reveal, so it would hand the reader a confident, smoothed lie.
// `--self-test` proves the chosen method adds no colours AND that the check can detect a
// smoothed one — a colour-count assertion that never fires is not a check.
//
// Every output is named  <label>-1x-native-nn<Z>x.png  and carries a caption strip burnt
// into the image itself, so a crop lifted into a report can never be mistaken for a
// high-DSF render. The filename alone is not enough: crops get pasted, renamed and
// screenshotted.
//
// Usage:
//   node bin/flagbridge-glyph-magnify.mjs --self-test
//   node bin/flagbridge-glyph-magnify.mjs --url <url> --selector <css> --zoom 6 \
//        --out <dir> --label footer [--cookie 'name=value'] [--width 1440]

import { execFileSync } from 'node:child_process';
import { spawn } from 'node:child_process';
import { mkdirSync, writeFileSync, rmSync, existsSync } from 'node:fs';
import { mkdtempSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';

// ---- CLI -------------------------------------------------------------------------
const argv = process.argv.slice(2);
const arg = (n, d = null) => {
  const i = argv.indexOf(`--${n}`);
  return i >= 0 && argv[i + 1] !== undefined ? argv[i + 1] : d;
};
const has = (n) => argv.includes(`--${n}`);

// ---- the upscale -----------------------------------------------------------------

/** `magick` (IM7) or `convert` (IM6), whichever this box has. */
function imBin() {
  for (const b of ['magick', 'convert']) {
    try {
      execFileSync(b, ['-version'], { stdio: 'ignore' });
      return b;
    } catch { /* try the next */ }
  }
  throw new Error('neither `magick` nor `convert` is on PATH — ImageMagick is required');
}

/** Distinct colour count. The mechanical test for "was this smoothed?". */
function colours(bin, file) {
  return Number(execFileSync(bin, [file, '-format', '%k', 'info:']).toString().trim());
}

/**
 * Upscale by PIXEL REPLICATION. `-sample` is the only resize in ImageMagick that is
 * defined as pure replication; `-resize` interpolates whatever `-interpolate` claims.
 */
function magnifyNearest(bin, src, dst, zoom) {
  execFileSync(bin, [src, '-sample', `${zoom * 100}%`, dst]);
}

/**
 * Count ZxZ blocks that are NOT uniform.
 *
 * This is the real guarantee, and it is better than counting colours for two reasons.
 * It is CONTENT-INDEPENDENT — a colour count only says "more than before", which two
 * different crops can differ on for innocent reasons (measured: two honest 6x captures of
 * different footer regions came to 185 and 491 colours, and reading that as evidence of
 * smoothing would have been wrong). And it is RE-VERIFIABLE by anyone holding only the
 * output file, via `--verify`, which a before/after count is not.
 *
 * In a true Zx pixel replication every ZxZ block is one flat colour. Any interpolation
 * breaks that on essentially every glyph edge.
 */
function nonUniformBlocks(bin, file, z, rows = null) {
  const [w, h] = execFileSync(bin, [file, '-format', '%w %h', 'info:'])
    .toString().trim().split(/\s+/).map(Number);
  const H = rows ? Math.min(h, rows) : h;
  const raw = execFileSync(bin, [file, '-depth', '8', 'RGB:-'], { maxBuffer: 1 << 30 });
  let bad = 0, tot = 0;
  for (let by = 0; by + z <= H; by += z) {
    for (let bx = 0; bx + z <= w; bx += z) {
      const o = (by * w + bx) * 3;
      const r = raw[o], g = raw[o + 1], b = raw[o + 2];
      let uni = true;
      for (let dy = 0; dy < z && uni; dy++) {
        const base = ((by + dy) * w + bx) * 3;
        for (let dx = 0; dx < z; dx++) {
          const q = base + dx * 3;
          if (raw[q] !== r || raw[q + 1] !== g || raw[q + 2] !== b) { uni = false; break; }
        }
      }
      tot++; if (!uni) bad++;
    }
  }
  return { bad, tot, w, h };
}

/**
 * Burn the method into the image. A filename survives until someone crops the picture
 * into a report; a caption survives that too, which is the whole point.
 */
function caption(bin, file, text) {
  execFileSync(bin, [
    file,
    '-background', '#101010', '-fill', '#f0c674', '-pointsize', '16',
    '-gravity', 'West', `label:${text}`,
    '-gravity', 'West', '-append', file,
  ]);
}

// ---- self-test -------------------------------------------------------------------
if (has('self-test')) {
  const bin = imBin();
  const d = mkdtempSync(join(tmpdir(), 'glyph-magnify-selftest-'));
  const src = join(d, 'src.png');
  let bad = 0;
  const ok = (c, m) => { console.log(`  ${c ? '\x1b[32mPASS\x1b[0m' : '\x1b[31mFAIL\x1b[0m'}  ${m}`); if (!c) bad++; };

  // 2x2, four known colours. Any interpolation invents intermediate values.
  execFileSync(bin, ['-size', '2x2', 'xc:none', '-depth', '8',
    '-draw', 'fill #000000 point 0,0 fill #ffffff point 1,0 fill #ff0000 point 0,1 fill #0000ff point 1,1',
    src]);
  const n0 = colours(bin, src);
  ok(n0 === 4, `fixture has 4 distinct colours (got ${n0})`);

  const nn = join(d, 'nn.png');
  magnifyNearest(bin, src, nn, 8);
  const n1 = colours(bin, nn);
  ok(n1 === n0, `nearest-neighbour 8x adds NO colours (${n0} -> ${n1})`);

  const [w, h] = execFileSync(bin, [nn, '-format', '%w %h', 'info:']).toString().split(' ').map(Number);
  ok(w === 16 && h === 16, `nearest-neighbour 8x scales 2x2 -> 16x16 (got ${w}x${h})`);

  // NON-VACUITY. A colour-count assertion that cannot fire proves nothing, so show the
  // smoothed method — the one that LOOKS like nearest-neighbour — failing the same check.
  const sm = join(d, 'smoothed.png');
  execFileSync(bin, [src, '-interpolate', 'Nearest', '-resize', '800%', sm]);
  const n2 = colours(bin, sm);
  ok(n2 > n0,
    `the check CAN fail: \`-interpolate Nearest -resize\` invents colours (${n0} -> ${n2}) ` +
    `— it reads as nearest-neighbour and is not`);

  rmSync(d, { recursive: true, force: true });
  console.log(bad === 0 ? '\nself-test: PASS' : `\nself-test: ${bad} FAILED`);
  process.exit(bad === 0 ? 0 : 1);
}

// ---- verify an existing artifact --------------------------------------------------
// The point of a burnt-in caption is that a reader can trust a crop. The point of THIS is
// that they do not have to: the claim on the image is mechanically checkable from the
// image alone, months later, by someone who did not run the capture.
if (has('verify')) {
  const bin = imBin();
  const file = arg('verify');
  const z = Number(arg('zoom', '6'));
  const rows = arg('rows') ? Number(arg('rows')) : null;
  if (!file || !existsSync(file)) { console.error(`--verify: no such file: ${file}`); process.exit(2); }
  const { bad, tot, w, h } = nonUniformBlocks(bin, file, z, rows);
  const ok = bad === 0 && tot > 0;
  console.log(JSON.stringify({
    ok, file, zoom: z, checked_rows: rows || h, image: `${w}x${h}`,
    non_uniform_blocks: bad, blocks_checked: tot,
    verdict: tot === 0
      ? 'VACUOUS: no complete blocks to check — the zoom or the crop is wrong'
      : (ok ? `pixel-replicated at ${z}x — these are delivered pixels`
            : `NOT pixel-replicated: ${bad}/${tot} blocks vary internally (smoothed or re-rasterized)`),
  }, null, 2));
  process.exit(ok ? 0 : 1);
}

// ---- capture ---------------------------------------------------------------------
const URL_ = arg('url');
const SEL = arg('selector');
const ZOOM = Number(arg('zoom', '6'));
const OUT = arg('out');
const LABEL = arg('label', 'region');
const COOKIE = arg('cookie');
const WIDTH = Number(arg('width', '1440'));
const HEIGHT = Number(arg('height', '1050'));

if (!URL_ || !SEL || !OUT) {
  console.error('usage: --url <url> --selector <css> --out <dir> [--zoom 6] [--label name] [--cookie k=v]');
  console.error('   or: --self-test');
  process.exit(2);
}
if (!Number.isInteger(ZOOM) || ZOOM < 1) {
  console.error(`--zoom must be a positive INTEGER (got ${arg('zoom')}). A fractional zoom ` +
    'cannot be done by pixel replication, and rounding it would silently reintroduce ' +
    'interpolation — the exact thing this tool exists to avoid.');
  process.exit(2);
}

const bin = imBin();
mkdirSync(OUT, { recursive: true });

// Minimal CDP client — same shape as the other renderers in bin/, so there is one
// mechanism to understand rather than two.
class CDP {
  constructor(ws) { this.ws = ws; this.id = 0; this.pending = new Map(); }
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

const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

const udd = mkdtempSync(join(tmpdir(), 'glyph-magnify-chrome-'));
const chrome = spawn('google-chrome', [
  '--headless=new', '--remote-debugging-port=0', `--user-data-dir=${udd}`,
  '--no-first-run', '--no-default-browser-check', '--disable-gpu',
  // NOT --force-device-scale-factor. The point is the browser's own 1x raster.
  '--hide-scrollbars', '--ignore-certificate-errors',
], { stdio: ['ignore', 'pipe', 'pipe'] });

let stderr = '';
chrome.stderr.on('data', (d) => (stderr += d.toString()));
const wsUrl = await new Promise((res, rej) => {
  const t = setTimeout(() => rej(new Error(`chrome did not expose DevTools\n${stderr.slice(-600)}`)), 20000);
  const scan = () => { const m = stderr.match(/ws:\/\/[^\s]+/); if (m) { clearTimeout(t); res(m[0]); } };
  chrome.stderr.on('data', scan); scan();
});

let cdp;
try {
  cdp = await CDP.connect(wsUrl);
  const { targetId } = await cdp.send('Target.createTarget', { url: 'about:blank' });
  const { sessionId } = await cdp.send('Target.attachToTarget', { targetId, flatten: true });
  await cdp.send('Page.enable', {}, sessionId);
  await cdp.send('Runtime.enable', {}, sessionId);
  await cdp.send('Network.enable', {}, sessionId);

  // deviceScaleFactor: 1 — the whole premise. This is what the browser paints to a screen.
  await cdp.send('Emulation.setDeviceMetricsOverride',
    { width: WIDTH, height: HEIGHT, deviceScaleFactor: 1, mobile: false }, sessionId);

  if (COOKIE) {
    const [name, ...rest] = COOKIE.split('=');
    const u = new URL(URL_);
    await cdp.send('Network.setCookie',
      { name, value: rest.join('='), domain: u.hostname, path: '/' }, sessionId);
  }

  await cdp.send('Page.navigate', { url: URL_ }, sessionId);
  for (let i = 0; i < 80; i++) {
    const r = await cdp.send('Runtime.evaluate', {
      expression: 'document.readyState === "complete" && document.fonts.status === "loaded"',
      returnByValue: true,
    }, sessionId);
    if (r.result && r.result.value === true) break;
    await sleep(250);
  }
  await sleep(500);

  const box = await cdp.send('Runtime.evaluate', {
    expression: `(() => {
      const el = document.querySelector(${JSON.stringify(SEL)});
      if (!el) return null;
      const r = el.getBoundingClientRect();
      return { x: r.x, y: r.y, width: r.width, height: r.height };
    })()`,
    returnByValue: true,
  }, sessionId);
  const rect = box.result && box.result.value;
  if (!rect) throw new Error(`selector ${SEL} matched no element at ${URL_}`);
  if (rect.width < 1 || rect.height < 1) {
    throw new Error(`selector ${SEL} has a zero-area box (${rect.width}x${rect.height}) — ` +
      'capturing it would produce an empty image that still looks like a result');
  }

  // clip.scale MUST be 1. Any other value re-rasterizes and reintroduces exactly the
  // high-DSF blindness this tool exists to avoid.
  const { data } = await cdp.send('Page.captureScreenshot', {
    format: 'png',
    clip: { x: Math.round(rect.x), y: Math.round(rect.y),
            width: Math.round(rect.width), height: Math.round(rect.height), scale: 1 },
    captureBeyondViewport: false,
  }, sessionId);

  const native = join(OUT, `${LABEL}-1x-native.png`);
  writeFileSync(native, Buffer.from(data, 'base64'));

  const out = join(OUT, `${LABEL}-1x-native-nn${ZOOM}x.png`);
  magnifyNearest(bin, native, out, ZOOM);

  // The guarantee, asserted at run time rather than promised in a comment. Checked on the
  // PURE magnification, before the caption strip is appended — the caption is antialiased
  // text and would fail a block test it was never meant to satisfy.
  const pure = nonUniformBlocks(bin, out, ZOOM);
  if (pure.bad > 0) {
    rmSync(out, { force: true });
    throw new Error(`UPSCALE SMOOTHED: ${pure.bad}/${pure.tot} blocks vary internally. ` +
      'Refusing to write an image that would misrepresent the delivered pixels.');
  }
  const magnifiedRows = pure.h;   // recorded so --verify can skip the caption strip

  caption(bin, out,
    ` 1x NATIVE CAPTURE - NEAREST-NEIGHBOUR x${ZOOM} - these are the DELIVERED pixels ` +
    `(NOT a deviceScaleFactor:${ZOOM} render) - ${LABEL} - ${new Date().toISOString()} `);

  console.log(JSON.stringify({
    ok: true, method: 'deviceScaleFactor:1 capture + nearest-neighbour upscale',
    zoom: ZOOM, selector: SEL, url: URL_,
    native, magnified: out,
    native_box: rect,
    pixel_replicated: true,
    blocks_checked: pure.tot,
    // The emitted file has a caption strip appended, so a re-check must look only at the
    // image rows above it. Without this number the artifact would not be re-verifiable,
    // and an unverifiable claim burnt into a picture is just a more confident assertion.
    magnified_rows: magnifiedRows,
    verify_with: `node bin/flagbridge-glyph-magnify.mjs --verify ${out} --zoom ${ZOOM} --rows ${magnifiedRows}`,
  }, null, 2));
} finally {
  try { cdp && cdp.close(); } catch { /* ignore */ }
  try { chrome.kill('SIGKILL'); } catch { /* ignore */ }
  rmSync(udd, { recursive: true, force: true });
}
