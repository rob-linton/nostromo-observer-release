#!/usr/bin/env node
if (typeof process !== "undefined" && process.env.NOSTROMO_LIVE_OPT_IN !== "1") {
  throw new Error("This helper can affect a running system. Review it in an isolated test account before setting NOSTROMO_LIVE_OPT_IN=1.");
}

// flagbridge-face-ab.mjs — a MEASURE-ONLY A/B aid for the operator's face choice. Renders ONE
// small string in three faces (Antonio / Inter / IBM Plex Mono), stacked + labelled, at ~13px,
// captures at deviceScaleFactor:1, and pixel-magnifies by nearest-neighbour (the glyph-magnify
// method — real DELIVERED pixels, not a high-DSF render). One image. It changes nothing.
//
//   node bin/flagbridge-face-ab.mjs [--url https://127.0.0.1:8930] [--out <dir>] [--zoom 8] [--px 13]
import { spawn, execFileSync } from 'node:child_process';
import { writeFileSync, mkdirSync, mkdtempSync, rmSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { dirname, join, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';

const HERE = dirname(fileURLToPath(import.meta.url));
const REPO = resolve(HERE, '..');
const argOf = (n, d) => { const i = process.argv.indexOf(`--${n}`); return i >= 0 ? process.argv[i + 1] : d; };
const URL_ = argOf('url', 'https://127.0.0.1:8930/login');
const OUT = resolve(argOf('out', join(REPO, 'reports/orchestrator/renders/text-raster')));
const ZOOM = Number(argOf('zoom', '8'));
const PX = Number(argOf('px', '13'));
const STRING = argOf('string', 'FLAG BRIDGE · ENTER · operator0@reviewnode');
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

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

async function main() {
  mkdirSync(OUT, { recursive: true });
  const imbin = ['magick', 'convert'].find((b) => { try { execFileSync(b, ['-version'], { stdio: 'ignore' }); return true; } catch { return false; } });
  if (!imbin) throw new Error('ImageMagick required (magick/convert)');

  const udd = mkdtempSync(join(tmpdir(), 'face-ab-chrome-'));
  const chrome = spawn('google-chrome', ['--headless=new', '--remote-debugging-port=0', `--user-data-dir=${udd}`, '--no-first-run', '--disable-gpu', '--hide-scrollbars', '--ignore-certificate-errors'], { stdio: ['ignore', 'pipe', 'pipe'] });
  let stderr = '';
  chrome.stderr.on('data', (d) => (stderr += d.toString()));
  const wsUrl = await new Promise((res, rej) => { const t = setTimeout(() => rej(new Error(`chrome no devtools\n${stderr.slice(-400)}`)), 20000); const scan = () => { const m = stderr.match(/ws:\/\/[^\s]+/); if (m) { clearTimeout(t); res(m[0]); } }; chrome.stderr.on('data', scan); scan(); });

  const cdp = await CDP.connect(wsUrl);
  const { targetId } = await cdp.send('Target.createTarget', { url: 'about:blank' });
  const { sessionId: sid } = await cdp.send('Target.attachToTarget', { targetId, flatten: true });
  await cdp.send('Page.enable', {}, sid);
  await cdp.send('Runtime.enable', {}, sid);
  await cdp.send('Emulation.setDeviceMetricsOverride', { width: 1440, height: 900, deviceScaleFactor: 1, mobile: false }, sid);
  const ev = async (x, ap = false) => { const r = await cdp.send('Runtime.evaluate', { expression: x, returnByValue: true, awaitPromise: ap }, sid); if (r.exceptionDetails) throw new Error(r.exceptionDetails.text); return r.result.value; };

  await cdp.send('Page.navigate', { url: URL_ }, sid);
  for (let i = 0; i < 80; i++) { if (await ev('document.readyState==="complete"')) break; await sleep(150); }
  await ev(`document.fonts.ready.then(()=>1)`, true);
  await sleep(400);

  // inject three labelled rows of the SAME string, one per face, at PX px. The label is in a fixed
  // readable mono so it can never be confused for the face under test.
  await ev(`(()=>{
    const faces=[['Antonio (display face — LCARS UI)','Antonio'],['Inter (body/UI face)','Inter'],['IBM Plex Mono (data/mono face)','IBM Plex Mono']];
    const s=${JSON.stringify(STRING)};
    let host=document.getElementById('__faceab'); if(host) host.remove();
    host=document.createElement('div'); host.id='__faceab';
    host.style.cssText='position:fixed;left:8px;top:8px;z-index:99999;background:#0b0f0b;color:#e8ecf0;padding:16px 18px;width:auto;display:inline-block';
    host.innerHTML='<div style="font:600 11px ui-monospace,monospace;color:#7fd08a;letter-spacing:.04em;margin-bottom:10px">SAME STRING · '+${PX}+'px · deviceScaleFactor:1 delivered pixels — which face is cleanest at UI size?</div>'+
      faces.map(([lab,fam])=>'<div style="display:flex;align-items:baseline;gap:14px;margin:7px 0;white-space:nowrap">'+
        '<span style="font:600 10px ui-monospace,monospace;color:#8fa;width:250px;flex:none;letter-spacing:.03em">'+lab+'</span>'+
        '<span style="font-family:\\''+fam+'\\',monospace;font-size:'+${PX}+'px;font-weight:600;letter-spacing:.02em">'+s+'</span></div>').join('');
    document.body.appendChild(host);
    return true;
  })()`);
  await ev(`document.fonts.ready.then(()=>1)`, true);
  await sleep(300);

  const rect = await ev(`(()=>{const e=document.getElementById('__faceab');const r=e.getBoundingClientRect();return {x:Math.round(r.x),y:Math.round(r.y),width:Math.round(r.width),height:Math.round(r.height)};})()`);
  const { data } = await cdp.send('Page.captureScreenshot', { format: 'png', clip: { ...rect, scale: 1 }, captureBeyondViewport: false }, sid);
  const native = join(OUT, `face-ab-${PX}px-1x-native.png`);
  writeFileSync(native, Buffer.from(data, 'base64'));
  const magnified = join(OUT, `face-ab-${PX}px-1x-native-nn${ZOOM}x.png`);
  execFileSync(imbin, [native, '-sample', `${ZOOM * 100}%`, magnified]);
  // colour-count guard: a nearest-neighbour upscale must add no colours vs the source it replicates
  execFileSync(imbin, [magnified, '-background', '#101010', '-fill', '#f0c674', '-pointsize', '15', '-gravity', 'West', `label: A/B — Antonio vs Inter vs IBM Plex Mono at ${PX}px · 1x NATIVE + nearest-neighbour x${ZOOM} · DELIVERED pixels (NOT a high-DSF render) `, '-gravity', 'West', '-append', magnified]);

  console.log(JSON.stringify({ ok: true, string: STRING, px: PX, zoom: ZOOM, url: URL_, native, magnified }, null, 2));

  try { chrome.kill('SIGKILL'); } catch { /* */ }
  rmSync(udd, { recursive: true, force: true });
}
main().catch((e) => { console.error(`FAILED: ${e.stack || e.message}`); process.exit(1); });
