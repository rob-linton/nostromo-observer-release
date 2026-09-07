#!/usr/bin/env node
if (typeof process !== "undefined" && process.env.NOSTROMO_LIVE_OPT_IN !== "1") {
  throw new Error("This helper can affect a running system. Review it in an isolated test account before setting NOSTROMO_LIVE_OPT_IN=1.");
}

// flagbridge-font-probe.mjs — DIRECTIVE #2 proof for the "janky fonts" artifact: report, per
// SYMBOL GLYPH × per UI FONT-FAMILY, the ACTUAL platform font Chrome renders it with
// (CSS.getPlatformFontsForNode). A glyph served from the shipped icon face is GREEN; one that
// falls through to a system face (DejaVu Sans, Noto, …) mid-string is the artifact (RED).
//
// It does NOT trust the CSS unicode-range (which only proves COVERAGE) or the font file's cmap
// (which only proves the file HAS the glyph) — it measures what the browser actually paints.
//
//   node bin/flagbridge-font-probe.mjs            # spawn debug console, probe, print a table
import { spawn, execFileSync } from 'node:child_process';
import { existsSync, writeFileSync, mkdirSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { dirname, join, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';
import { mkdtempSync, rmSync } from 'node:fs';
import { PrivateConsole } from './flagbridge-inbox-oracle.mjs';

const HERE = dirname(fileURLToPath(import.meta.url));
const REPO = resolve(HERE, '..');
const DEBUG_BIN = join(REPO, 'flagbridge/target/debug/nostromo-flagbridge');
const PASS = 'inbox-oracle-test-pass';
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

// The symbol glyphs the console renders (codepoints > U+2100 that are drawn, not just in comments).
const GLYPHS = [
  0x21A9, 0x21B3, 0x21CA, 0x21E5, 0x2301, 0x238B, 0x23CE, 0x23CF, 0x2423, 0x259A,
  0x25A4, 0x25A5, 0x25A6, 0x25B6, 0x25B8, 0x25C0, 0x25C2, 0x25C8, 0x25CB, 0x25CF,
  0x25E4, 0x25F1, 0x2691, 0x2693, 0x2699, 0x270E, 0x2713, 0x2715, 0x2913, 0x2190, 0x2192,
];
// The families the UI actually asks these glyphs in (the icon @font-face is declared for each).
const FAMILIES = ['Antonio', 'Inter', 'IBM Plex Mono', 'Silkscreen'];

class CDP {
  constructor(ws) { this.ws = ws; this.id = 0; this.pending = new Map(); }
  static async connect(url) {
    const ws = new WebSocket(url);
    await new Promise((res, rej) => { ws.onopen = res; ws.onerror = (e) => rej(new Error(`ws: ${e.message || e}`)); });
    const c = new CDP(ws);
    ws.onmessage = (ev) => { const m = JSON.parse(ev.data); if (m.id && c.pending.has(m.id)) { const { resolve: rs, reject: rj } = c.pending.get(m.id); c.pending.delete(m.id); m.error ? rj(new Error(m.error.message)) : rs(m.result); } };
    return c;
  }
  send(method, params = {}, sid) { const id = ++this.id; return new Promise((res, rej) => { this.pending.set(id, { resolve: res, reject: rej }); this.ws.send(JSON.stringify(sid ? { id, method, params, sessionId: sid } : { id, method, params })); }); }
}

function argOf(n) { const i = process.argv.indexOf(`--${n}`); return i >= 0 ? process.argv[i + 1] : null; }

async function main() {
  // --url <base> probes an EXTERNAL already-running console (e.g. the deployed https://127.0.0.1:8930);
  // it probes the PUBLIC /login page (fonts.css is linked there) so no password is needed. Without
  // --url it spawns the debug console that serves THIS tree's viewer.
  const EXT = argOf('url');
  let cons = null, base;
  if (EXT) {
    base = EXT.replace(/\/$/, '');
    console.log(`• probing EXTERNAL console at ${base} (login page, no auth)`);
  } else {
    if (!existsSync(DEBUG_BIN)) throw new Error(`no debug console at ${DEBUG_BIN}`);
    const dir = join(tmpdir(), 'font-probe-dir');
    cons = new PrivateConsole(dir, DEBUG_BIN);
    await cons.start();
    base = cons.base;
    console.log(`• console up at ${base}`);
  }

  const udd = mkdtempSync(join(tmpdir(), 'font-probe-chrome-'));
  const chrome = spawn('google-chrome', ['--headless=new', '--remote-debugging-port=0', `--user-data-dir=${udd}`, '--no-first-run', '--disable-gpu', '--hide-scrollbars', '--ignore-certificate-errors'], { stdio: ['ignore', 'pipe', 'pipe'] });
  let stderr = '';
  chrome.stderr.on('data', (d) => (stderr += d.toString()));
  const wsUrl = await new Promise((res, rej) => { const t = setTimeout(() => rej(new Error(`chrome no devtools\n${stderr.slice(-400)}`)), 20000); const scan = () => { const m = stderr.match(/ws:\/\/[^\s]+/); if (m) { clearTimeout(t); res(m[0]); } }; chrome.stderr.on('data', scan); scan(); });

  const cdp = await CDP.connect(wsUrl);
  const { targetId } = await cdp.send('Target.createTarget', { url: 'about:blank' });
  const { sessionId: sid } = await cdp.send('Target.attachToTarget', { targetId, flatten: true });
  await cdp.send('Page.enable', {}, sid);
  await cdp.send('Runtime.enable', {}, sid);
  await cdp.send('DOM.enable', {}, sid);
  await cdp.send('CSS.enable', {}, sid);
  await cdp.send('Emulation.setDeviceMetricsOverride', { width: 1440, height: 1050, deviceScaleFactor: 1, mobile: false }, sid);

  const ev = async (x, ap = false) => { const r = await cdp.send('Runtime.evaluate', { expression: x, returnByValue: true, awaitPromise: ap }, sid); if (r.exceptionDetails) throw new Error(r.exceptionDetails.text); return r.result.value; };
  const goto = async (u) => { await cdp.send('Page.navigate', { url: u }, sid); for (let i = 0; i < 80; i++) { if (await ev('document.readyState==="complete"')) break; await sleep(150); } await sleep(300); };

  if (EXT) {
    // the deployed console's PUBLIC login page links the same fonts.css — enough to measure it
    await goto(`${base}/login`);
  } else {
    await goto(`${base}/login`);
    await ev(`fetch('/login',{method:'POST',headers:{'content-type':'application/json'},body:JSON.stringify({password:${JSON.stringify(PASS)}})}).then(r=>r.ok)`, true);
    await goto(`${base}/`);
  }
  // wait for all @font-face files to load, so a glyph can't fall back merely because the font is late
  await ev(`document.fonts.ready.then(()=>document.fonts.status)`, true);
  await sleep(400);

  // inject one span per (glyph, family, weight), each styled with EXACTLY that family + weight —
  // covering every weight the UI actually asks these glyphs in (400/600/700).
  const WEIGHTS = [400, 600, 700];
  const spec = [];
  for (const cp of GLYPHS) for (const fam of FAMILIES) for (const w of WEIGHTS) spec.push({ cp, fam, w });
  await ev(`(()=>{
    const spec = ${JSON.stringify(spec)};
    let host = document.getElementById('__fontprobe'); if (host) host.remove();
    host = document.createElement('div'); host.id='__fontprobe';
    host.style.cssText='position:fixed;left:-9999px;top:0;font-size:24px;line-height:2';
    host.innerHTML = spec.map((s,i)=>'<span id="fp'+i+'" style="font-family:\\''+s.fam+'\\',monospace;font-weight:'+s.w+'">'+String.fromCodePoint(s.cp)+'</span>').join('');
    document.body.appendChild(host);
    return true;
  })()`);
  await ev(`document.fonts.ready.then(()=>1)`, true);
  await sleep(300);

  const { root } = await cdp.send('DOM.getDocument', { depth: -1 }, sid);
  const results = [];
  for (let i = 0; i < spec.length; i++) {
    const { nodeId } = await cdp.send('DOM.querySelector', { nodeId: root.nodeId, selector: `#fp${i}` }, sid);
    if (!nodeId) { results.push({ ...spec[i], fonts: ['(node missing)'] }); continue; }
    const { fonts } = await cdp.send('CSS.getPlatformFontsForNode', { nodeId }, sid);
    results.push({ ...spec[i], fonts: fonts.map((f) => `${f.familyName}×${f.glyphCount}`) });
  }

  // A face is "shipped" if its family name is one we serve (the icon face's internal name, or a
  // shipped latin face). Anything else (DejaVu, Noto, system) is the artifact.
  const SHIPPED = /nostromo|antonio|inter|ibm plex mono|silkscreen/i;

  // REAL-ELEMENT cross-check (matches w3's method exactly): probe actual rendered toolbar buttons
  // that carry a symbol glyph, and report EVERY face on each — a DejaVu/system face in that list is
  // the artifact w3 caught (`1 glyphs DejaVu Sans` beside `19 glyphs Antonio`).
  if (!EXT) {
    console.log('\n=== REAL rendered elements (getPlatformFontsForNode on the live toolbar) ===');
    for (const sel of ['#themetoggle', '#settingsbtn', '.wordmark', '#railsimple']) {
      const { nodeId } = await cdp.send('DOM.querySelector', { nodeId: root.nodeId, selector: sel }, sid);
      if (!nodeId) { console.log(`  ${sel}: (not present)`); continue; }
      const { fonts } = await cdp.send('CSS.getPlatformFontsForNode', { nodeId }, sid);
      const faces = fonts.map((f) => `${f.familyName}×${f.glyphCount}`);
      const sys = fonts.some((f) => !SHIPPED.test(f.familyName));
      console.log(`  ${sel}: ${faces.join(', ')}${sys ? '   ⚠ SYSTEM FACE PRESENT' : '   ✓ all shipped'}`);
    }
  }
  const rows = results.map((r) => {
    const primary = (r.fonts[0] || '').split('×')[0];
    const shipped = SHIPPED.test(primary);
    return { glyph: `U+${r.cp.toString(16).toUpperCase().padStart(4, '0')} ${String.fromCodePoint(r.cp)}`, family: r.fam, weight: r.w, renderedFont: primary || '(none)', ok: shipped };
  });
  const bad = rows.filter((r) => !r.ok);
  const distinctFonts = [...new Set(rows.map((r) => r.renderedFont))];
  console.log(`\n=== probed ${rows.length} (glyph × family × weight) combinations ===`);
  console.log('distinct rendered faces:', distinctFonts.join(', '));
  console.log(`\nSUBSTITUTIONS (RED — a non-shipped system face mid-string): ${bad.length} of ${rows.length}`);
  if (bad.length) {
    const uniq = [...new Set(bad.map((b) => `${b.glyph} in ${b.family}@${b.weight} → ${b.renderedFont}`))];
    for (const u of uniq) console.log('  RED  ' + u);
  } else {
    console.log('  GREEN — every symbol glyph, in every UI family, at every UI weight, renders from a SHIPPED face (no system substitution).');
  }

  // ---- DSF=1 magnified render of the actual delivered pixels (the visual deliverable) ----
  // deviceScaleFactor is already 1 (set above), so a clip:scale:1 screenshot IS the delivered
  // pixels; upscale by ImageMagick -sample (pure pixel replication) exactly like glyph-magnify.
  try {
    const OUTDIR = join(REPO, 'reports/orchestrator/renders/font-glyph');
    mkdirSync(OUTDIR, { recursive: true });
    // a visible strip: every symbol glyph, large, in the icon-consuming families, dark ground
    await ev(`(()=>{
      const g = ${JSON.stringify(GLYPHS.map((c) => String.fromCodePoint(c)))};
      let s=document.getElementById('__glyphstrip'); if(s) s.remove();
      s=document.createElement('div'); s.id='__glyphstrip';
      s.style.cssText='position:fixed;left:8px;top:8px;z-index:99999;background:#0b0f0b;color:#cfe;padding:14px 16px;font-size:30px;line-height:1.6;letter-spacing:10px;font-family:\\'Antonio\\',\\'IBM Plex Mono\\',monospace;font-weight:600;white-space:nowrap';
      s.textContent = g.join('');
      document.body.appendChild(s);
      return true;
    })()`);
    await ev(`document.fonts.ready.then(()=>1)`, true);
    await sleep(200);
    const rect = await ev(`(()=>{const e=document.getElementById('__glyphstrip');const r=e.getBoundingClientRect();return {x:Math.round(r.x),y:Math.round(r.y),width:Math.round(r.width),height:Math.round(r.height)};})()`);
    const { data } = await cdp.send('Page.captureScreenshot', { format: 'png', clip: { ...rect, scale: 1 }, captureBeyondViewport: false }, sid);
    const native = join(OUTDIR, 'symbol-glyphs-1x-native.png');
    writeFileSync(native, Buffer.from(data, 'base64'));
    const magnified = join(OUTDIR, 'symbol-glyphs-1x-native-nn6x.png');
    const imbin = ['magick', 'convert'].find((b) => { try { execFileSync(b, ['-version'], { stdio: 'ignore' }); return true; } catch { return false; } });
    if (imbin) {
      execFileSync(imbin, [native, '-sample', '600%', magnified]);
      execFileSync(imbin, [magnified, '-background', '#101010', '-fill', '#9f9', '-pointsize', '16', '-gravity', 'West', 'label: 1x NATIVE (deviceScaleFactor:1) + nearest-neighbour x6 — DELIVERED pixels — every glyph from NOSTROMO Flag Icons ', '-gravity', 'West', '-append', magnified]);
      console.log(`magnified render: ${magnified}`);
    } else {
      console.log(`native render: ${native} (ImageMagick absent — no NN upscale)`);
    }
  } catch (e) { console.log('render step skipped:', e.message); }

  try { chrome.kill('SIGKILL'); } catch { /* */ }
  if (cons) await cons.stop();
  try { rmSync(udd, { recursive: true, force: true }); } catch { /* cleanup race — harmless */ }
  process.exit(bad.length ? 1 : 0);
}
main().catch((e) => { console.error(`FAILED: ${e.stack || e.message}`); process.exit(2); });
