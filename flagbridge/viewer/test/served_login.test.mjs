// node --test: the served LOGIN page is inside the theme + responsive contract (P4-assets,
// UX spec §9.4 item 10) and the display/body faces are self-hosted from the binary
// (§9.4 item 7). Sibling of served_console.test.mjs — same served-surface pattern: read the
// files the daemon embeds and assert the properties, so a merged-but-unwired asset FAILS here.
// Every scanning assertion carries a non-vacuity floor (scanned ≥ N) so it can't pass on an
// empty match.

import test from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync, existsSync, statSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import { dirname, join } from 'node:path';

const here = dirname(fileURLToPath(import.meta.url));
const read = (p) => readFileSync(join(here, '..', p), 'utf8');
const login = read('login.html');
const fontsCss = read('assets/fonts.css');
const THEMES = ['crt', 'light', 'dark', 'lcars'];

test('login.html carries the shared token contract for ALL four themes', () => {
  assert.ok(/:root\s*\{/.test(login), 'bare :root (the crt default) token block');
  for (const t of ['light', 'dark', 'lcars']) {
    assert.ok(new RegExp(`:root\\[data-theme="${t}"\\]\\s*\\{`).test(login), `${t} token block`);
  }
  // The semantic contract names (index.html's), not the old ad-hoc login palette.
  for (const tok of ['--ground', '--surface', '--text-primary', '--accent', '--crit', '--focus-ring']) {
    assert.ok(login.includes(`${tok}:`), `defines ${tok}`);
  }
  assert.ok(!/color:\s*#9f9/.test(login), 'no stranded hardcoded crt hex on a rule');
});

test('login.html applies the persisted console theme (localStorage) with a crt fallback', () => {
  assert.ok(/nostromo-flag-settings/.test(login), 'reads the console settings key');
  assert.ok(/documentElement\.dataset\.theme/.test(login), 'sets [data-theme] on :root');
  for (const t of THEMES) assert.ok(login.includes(`'${t}'`), `known-theme list includes ${t}`);
  assert.ok(/var t = 'crt'/.test(login), 'falls back to crt');
  assert.ok(login.indexOf('dataset.theme') < login.indexOf('<body>'), 'theme is applied in <head>, before first paint');
});

test('login.html is responsive: 100dvh (+100vh fallback), fluid card, 44px targets, focus-visible', () => {
  assert.ok(/min-height:\s*100vh/.test(login), '100vh fallback line');
  assert.ok(/min-height:\s*100dvh/.test(login), '100dvh dynamic viewport');
  assert.ok(login.indexOf('min-height: 100vh') < login.indexOf('min-height: 100dvh'), 'fallback precedes dvh (so dvh wins where supported)');
  assert.ok(/width:\s*min\(320px,\s*calc\(100% - 32px\)\)/.test(login), 'card width min(320px, 100% - 32px)');
  assert.ok(/min-height:\s*44px/.test(login), '44px tap targets');
  assert.ok(/:focus-visible/.test(login), 'focus-visible ring');
  assert.ok(!/height:\s*100vh;/.test(login.replace(/min-height:[^;]+;/g, '')), 'no fixed height:100vh (the old un-responsive rule)');
});

test('login.html shows the session-expired message and restores `next` defensively', () => {
  assert.ok(/Session expired — sign in to continue/.test(login), 'the expired message text');
  assert.ok(/params\.get\('reason'\) === 'expired'/.test(login), 'reads ?reason=expired');
  assert.ok(/params\.get\('next'\)/.test(login), 'reads ?next=');
  assert.ok(/location\.href = safeNext\(\)/.test(login), 'a successful login returns to next');
  assert.ok(/\? next : '\/'/.test(login), 'falls back to / when next is absent or unsafe');
  assert.ok(/\^\\\/\(\?!\[\\\/\\\\\]\)/.test(login), 'next must be a same-origin path (rejects // and /\\)');
});

test('login.html links the self-hosted fonts.css and makes no third-party font request', () => {
  assert.ok(/href="\/assets\/fonts\.css"/.test(login), 'links /assets/fonts.css');
  assert.ok(!/fonts\.googleapis\.com/.test(login) && !/fonts\.gstatic\.com/.test(login), 'no Google Fonts request');
});

test('fonts.css self-hosts Antonio 400/500/600/700 + Inter 400/500/600 with font-display:swap', () => {
  const faces = fontsCss.match(/@font-face\s*\{[^}]*\}/g) || [];
  assert.ok(faces.length >= 7, `scanned ≥7 faces (got ${faces.length})`); // non-vacuity
  const want = [['Antonio', 400], ['Antonio', 500], ['Antonio', 600], ['Antonio', 700], ['Inter', 400], ['Inter', 500], ['Inter', 600]];
  for (const [fam, w] of want) {
    const f = faces.find((x) => x.includes(`'${fam}'`) && new RegExp(`font-weight:\\s*${w}\\b`).test(x));
    assert.ok(f, `${fam} ${w} face declared`);
    assert.ok(/font-display:\s*swap/.test(f), `${fam} ${w} uses font-display:swap`);
    assert.ok(/format\('woff2'\)/.test(f), `${fam} ${w} is woff2`);
    assert.ok(/url\('\/assets\/fonts\/[^']+\.woff2'\)/.test(f), `${fam} ${w} is served from /assets/fonts/`);
  }
  assert.ok(!/googleapis|gstatic/.test(fontsCss), 'fonts.css references no third-party host');
});

test('every woff2 fonts.css references exists, is a real woff2, and ships with its licence + provenance', () => {
  const urls = [...new Set([...fontsCss.matchAll(/url\('\/assets\/fonts\/([^']+\.woff2)'\)/g)].map((m) => m[1]))];
  assert.ok(urls.length >= 2, `scanned ≥2 font files (got ${urls.length})`); // non-vacuity
  for (const u of urls) {
    const p = join(here, '..', 'assets', 'fonts', u);
    assert.ok(existsSync(p), `${u} exists on the serve path`);
    assert.ok(statSync(p).size > 1000, `${u} is not a stub`);
    assert.equal(readFileSync(p).subarray(0, 4).toString('latin1'), 'wOF2', `${u} has the woff2 magic bytes`);
  }
  for (const l of ['OFL-Antonio.txt', 'OFL-Inter.txt', 'SOURCES.md']) {
    assert.ok(existsSync(join(here, '..', 'assets', 'fonts', l)), `${l} present`);
  }
  const sources = read('assets/fonts/SOURCES.md');
  for (const u of urls) assert.ok(sources.includes(u), `SOURCES.md records ${u}`);
  assert.ok((sources.match(/[0-9a-f]{64}/g) || []).length >= urls.length, 'SOURCES.md carries a sha256 per file');
});
