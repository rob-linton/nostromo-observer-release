#!/usr/bin/env node
if (typeof process !== "undefined" && process.env.NOSTROMO_LIVE_OPT_IN !== "1") {
  throw new Error("This helper can affect a running system. Review it in an isolated test account before setting NOSTROMO_LIVE_OPT_IN=1.");
}

// bin/render-term-wheel-probe.mjs — MEASURE (DIRECTIVE #2) the console term wheel-capture behavior
// and RENDER the focus cue (DIRECTIVE #4). Operator item console-term-scroll-focus-capture:
// clicking INTO a term should capture the mouse-wheel to that term; clicking OUT returns the wheel
// to the surrounding scroll view.
//
// Uses TRUSTED wheels (CDP Input.dispatchMouseEvent type:mouseWheel) — synthetic WheelEvents don't
// drive native scrolling. Probes: (a) unfocused wheel over a term -> does the SURROUNDING scroll
// (RED = chains, not captured)? (b) after clicking the term -> is the wheel captured (surrounding
// stays put)? (c) after clicking OUT -> is the wheel released (surrounding scrolls)? Reports the
// focus/handler state + renders the term with the wheel-owning cue.
//
// Usage: node bin/render-term-wheel-probe.mjs [outDir]

import { spawn } from 'node:child_process';
import { mkdirSync, writeFileSync, readFileSync, existsSync } from 'node:fs';
import { createServer } from 'node:net';
import { tmpdir } from 'node:os';
import { dirname, join, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';
import { PrivateConsole } from './flagbridge-inbox-oracle.mjs';

const HERE = dirname(fileURLToPath(import.meta.url));
const REPO = resolve(HERE, '..');
const GATE = join(REPO, 'bin/flagbridge-gate.mjs');
const PASS = 'inbox-oracle-test-pass';
const BIN = join(REPO, 'flagbridge/target/debug/nostromo-flagbridge');
const OUT = resolve(process.argv[2] || join(REPO, 'reports/orchestrator/renders/term-wheel'));
const DIR = join(tmpdir(), 'term-wheel-dir');
const W = 1680, H = 1050;
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
function extractFn(src, n){const i=src.indexOf(`function ${n}(`);let d=0;const j=src.indexOf('{',i);for(let k=j;k<src.length;k++){if(src[k]==='{')d++;else if(src[k]==='}'&&--d===0)return src.slice(i,k+1);}throw new Error('x');}
function freePort(){return new Promise((res,rej)=>{const s=createServer();s.listen(0,'127.0.0.1',()=>{const{port}=s.address();s.close(()=>res(port));});s.on('error',rej);});}
class CDP{constructor(ws){this.ws=ws;this.id=0;this.p=new Map();}static async connect(u){const ws=new WebSocket(u);await new Promise((res,rej)=>{ws.onopen=res;ws.onerror=(e)=>rej(new Error(e.message||e));});const c=new CDP(ws);ws.onmessage=(ev)=>{const m=JSON.parse(ev.data);if(m.id&&c.p.has(m.id)){const{resolve:rs,reject:rj}=c.p.get(m.id);c.p.delete(m.id);m.error?rj(new Error(m.error.message)):rs(m.result);}};return c;}send(method,params={},sid){const id=++this.id;return new Promise((res,rej)=>{this.p.set(id,{resolve:res,reject:rej});this.ws.send(JSON.stringify(sid?{id,method,params,sessionId:sid}:{id,method,params}));});}}
function initScript(payloads){const P=payloads;const rf=window.fetch.bind(window);window.fetch=(url,opts)=>{const u=String(url);const j=(o)=>Promise.resolve(new Response(JSON.stringify(o),{status:200,headers:{'content-type':'application/json'}}));if(u.startsWith('/api/fleet'))return j(P.fleet);if(u.startsWith('/api/questions')&&!/\/answer/.test(u))return j(P.questions);if(P.ship&&/^\/api\/ships\/[^/?]+$/.test(u))return j(P.ship);return rf(url,opts);};}

async function main(){
  mkdirSync(OUT,{recursive:true}); mkdirSync(DIR,{recursive:true});
  if(!existsSync(BIN)) throw new Error(`no debug console at ${BIN}`);
  const syntheticFleet=eval('('+extractFn(readFileSync(GATE,'utf8'),'syntheticFleet').replace(/^function syntheticFleet/,'function')+')');
  const payloads=syntheticFleet('populated');
  const cons=new PrivateConsole(DIR,BIN); await cons.start();

  const port=await freePort(); const udd=join(tmpdir(),`wheel-chrome-${process.pid}`);
  const chrome=spawn('google-chrome',['--headless=new',`--remote-debugging-port=${port}`,'--no-first-run',`--user-data-dir=${udd}`,'--disable-gpu','--disable-dev-shm-usage','--hide-scrollbars',`--window-size=${W},${H}`,'about:blank'],{stdio:['ignore','ignore','ignore']});
  let ws=null; const dl=Date.now()+20000;
  while(Date.now()<dl&&!ws){try{const r=await fetch(`http://127.0.0.1:${port}/json/version`);if(r.ok)ws=(await r.json()).webSocketDebuggerUrl;}catch{}if(!ws)await sleep(150);}
  const cdp=await CDP.connect(ws);
  const {targetId}=await cdp.send('Target.createTarget',{url:'about:blank'});
  const {sessionId:sid}=await cdp.send('Target.attachToTarget',{targetId,flatten:true});
  await cdp.send('Page.enable',{},sid); await cdp.send('Runtime.enable',{},sid); await cdp.send('Input.enable',{},sid).catch(()=>{});
  await cdp.send('Emulation.setDeviceMetricsOverride',{width:W,height:H,deviceScaleFactor:1,mobile:false},sid);
  const ev=async(x,ap=false)=>{const r=await cdp.send('Runtime.evaluate',{expression:x,returnByValue:true,awaitPromise:ap},sid);if(r.exceptionDetails)throw new Error(r.exceptionDetails.text);return r.result.value;};
  const goto=async(u)=>{await cdp.send('Page.navigate',{url:u},sid);for(let i=0;i<60;i++){if(await ev('document.readyState==="complete"'))break;await sleep(150);}await sleep(400);};
  const shot=async(f,sel)=>{let p={format:'png'};if(sel){const r=await ev(`(()=>{const e=document.querySelector(${JSON.stringify(sel)});if(!e)return null;const b=e.getBoundingClientRect();return {x:Math.max(0,b.x-6),y:Math.max(0,b.y-6),width:Math.min(${W},b.width+12),height:b.height+12};})()`);if(r)p.clip={...r,scale:1};}const{data}=await cdp.send('Page.captureScreenshot',p,sid);writeFileSync(join(OUT,f),Buffer.from(data,'base64'));};
  const wheel=async(x,y,dy)=>{await cdp.send('Input.dispatchMouseEvent',{type:'mouseWheel',x,y,deltaX:0,deltaY:dy},sid);await sleep(150);};
  const click=async(x,y)=>{await cdp.send('Input.dispatchMouseEvent',{type:'mousePressed',x,y,button:'left',clickCount:1},sid);await cdp.send('Input.dispatchMouseEvent',{type:'mouseReleased',x,y,button:'left',clickCount:1},sid);await sleep(200);};

  await goto(`${cons.base}/login`);
  await ev(`fetch('/login',{method:'POST',headers:{'content-type':'application/json'},body:JSON.stringify({password:${JSON.stringify(PASS)}})}).then(r=>r.ok)`,true);
  await cdp.send('Page.addScriptToEvaluateOnNewDocument',{source:`(${initScript.toString()})(${JSON.stringify(payloads)})`},sid);
  await goto(`${cons.base}/`);
  for(let i=0;i<40;i++){if(await ev(`document.querySelectorAll('#wall .ship').length>=6`))break;await sleep(200);}
  await ev(`(()=>{const b=document.querySelector('#wall .ship');if(b)b.click();return !!b;})()`);
  for(let i=0;i<40;i++){if(await ev(`document.querySelectorAll('#shiptiles .tile').length>=4`))break;await sleep(200);}
  await sleep(800);
  // give the first term real scrollback so we can prove the wheel scrolls the TERM (not just the
  // surrounding) — the [init] line alone is not scrollable.
  await ev(`(()=>{const m=window.__flagTiles; if(!m||!m.size)return false; const t=[...m.values()][0]; for(let i=0;i<200;i++) t.term.write('scrollback line '+i+'\\r\\n'); t.term.scrollToBottom(); return true;})()`);
  await sleep(400);

  // the surrounding scroll containers + the first term's geometry
  const geo=async()=>ev(`(()=>{
    const q=s=>{const e=document.querySelector(s);return e?{top:Math.round(e.scrollTop),maxable:e.scrollHeight>e.clientHeight}:null;};
    const tile=document.querySelector('#shiptiles .tile'); const tr=tile?tile.getBoundingClientRect():null;
    const wheelOwnClass = !!document.querySelector('#shiptiles .tile.wheel-own');
    const vp = document.querySelector('#shiptiles .tile .xterm-viewport');
    const termVp = vp ? {top:Math.round(vp.scrollTop), scrollable: vp.scrollHeight>vp.clientHeight} : null;
    return {
      workspace:q('main.workspace'), panelB:q('#drillview .panel-b'), tiles:q('#shiptiles'),
      termCenter: tr?{x:Math.round(tr.x+tr.width/2), y:Math.round(tr.y+tr.height/2)}:null,
      hasWheelHandler: (window.__termWheelWired===true),
      termVp,
      wheelOwnCue: wheelOwnClass,
    };
  })()`);
  const resetScroll=async()=>ev(`(()=>{for(const s of ['main.workspace','#drillview .panel-b','#shiptiles']){const e=document.querySelector(s);if(e)e.scrollTop=0;}})()`);
  const surroundingMoved=async(before)=>{const a=await geo();const d=(k)=>((a[k]&&before[k])?a[k].top-before[k].top:0);const tv=(a.termVp&&before.termVp)?a.termVp.top-before.termVp.top:0;return {workspace:d('workspace'),panelB:d('panelB'),tiles:d('tiles'),termScrolled:tv};};

  // Synthetic cancelable WheelEvent on the term viewport: dispatchEvent returns false iff a
  // listener called preventDefault. This proves the CAPTURE logic (CDP mouseWheel scrolls via the
  // compositor and ignores preventDefault, so it can't show it).
  const wheelCancelled = async () => ev(`(()=>{
    const vp = document.querySelector('#shiptiles .tile .xterm-viewport') || document.querySelector('#shiptiles .tile .term');
    const e = new WheelEvent('wheel', {deltaY:120, bubbles:true, cancelable:true});
    const notPrevented = vp.dispatchEvent(e);
    return { cancelled: notPrevented === false, defaultPrevented: e.defaultPrevented };
  })()`);
  const g0=await geo();
  const report={termCenter:g0.termCenter, hasWheelHandler:g0.hasWheelHandler, wheelOwnCueInitially:g0.wheelOwnCue, scrollables:{workspace:g0.workspace,panelB:g0.panelB,tiles:g0.tiles}};

  // (1) UNFOCUSED wheel over the term — does the surrounding scroll (RED = chains)?
  await resetScroll(); let b=await geo();
  await wheel(g0.termCenter.x, g0.termCenter.y, 300);
  report.A_unfocused_wheel_over_term__surrounding_moved = await surroundingMoved(b);

  // (2) CLICK the term, then wheel — is the wheel captured (surrounding stays)?
  await ev(`document.querySelector('#shiptiles .tile').click()`); await sleep(200);
  const gAfterClick=await geo();
  report.B_after_click__wheelOwnCue = gAfterClick.wheelOwnCue;
  report.B2_focused_synthetic_wheel_cancelled = await wheelCancelled();
  await resetScroll(); b=await geo();
  await wheel(g0.termCenter.x, g0.termCenter.y, 300);
  report.C_focused_wheel_over_term__surrounding_moved = await surroundingMoved(b);

  // (3) CLICK OUT (the fleet wall), then wheel over the surrounding — is it released?
  const wallC=await ev(`(()=>{const w=document.querySelector('#wall');const r=w.getBoundingClientRect();return {x:Math.round(r.x+40),y:Math.round(r.y+40)};})()`);
  await ev(`document.querySelector('#wall .ship, #wall').click()`); await sleep(200);
  const gAfterOut=await geo();
  report.D_after_click_out__wheelOwnCue = gAfterOut.wheelOwnCue;
  report.D2_released_synthetic_wheel_cancelled = await wheelCancelled();
  await resetScroll(); b=await geo();
  await wheel(g0.termCenter.x, g0.termCenter.y, 300);
  report.E_released_wheel_over_term__surrounding_moved = await surroundingMoved(b);

  // renders: the FIRST term with the wheel-owning cue (click it), and the same view unfocused.
  await ev(`document.querySelector('#shiptiles .tile').click()`); await sleep(250);
  await shot('term-wheel-FOCUSED-cue.png', '#drillship');
  await ev(`document.querySelector('#wall .ship, #wall').click()`); await sleep(250);
  await shot('term-wheel-UNFOCUSED.png', '#drillship');

  writeFileSync(join(OUT,'term-wheel-probe.json'), JSON.stringify(report,null,2));
  console.log(JSON.stringify(report,null,2));
  try{chrome.kill('SIGKILL');}catch{} await cons.stop();
}
main().catch((e)=>{console.error(`FAILED: ${e.stack||e.message}`);process.exit(1);});
