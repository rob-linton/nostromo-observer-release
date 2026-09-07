// node --test: the served LOGIN page — the first screen anyone sees — is a designed LCARS
// welcome (operator directive 2026-09-06: "make the first registration screen more beautiful"
// + "make the star trek theme the default"), inside the theme + responsive contract (UX spec
// §9.4 item 10), with the display/body faces self-hosted from the binary (§9.4 item 7).
// Sibling of served_console.test.mjs — same served-surface pattern: read the files the daemon
// embeds and assert the properties, so a merged-but-unwired asset FAILS here. Every scanning
// assertion carries a non-vacuity floor (scanned ≥ N) so it can't pass on an empty match.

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
const head = login.slice(0, login.indexOf('<body>'));

test('login.html carries the shared token contract for ALL four themes', () => {
  assert.ok(/:root\s*\{/.test(login), 'bare :root (the crt block) token block');
  for (const t of ['light', 'dark', 'lcars']) {
    assert.ok(new RegExp(`:root\\[data-theme="${t}"\\]\\s*\\{`).test(login), `${t} token block`);
  }
  for (const tok of ['--ground', '--surface', '--text-primary', '--accent', '--crit', '--focus-ring', '--frame', '--font-display']) {
    assert.ok(login.includes(`${tok}:`), `defines ${tok}`);
  }
  assert.ok(!/color:\s*#9f9/.test(login), 'no stranded hardcoded crt hex on a rule');
});

test('LCARS is the DEFAULT: <html data-theme="lcars"> + lcars fallback; the persisted theme still wins', () => {
  assert.ok(/<html[^>]*\sdata-theme="lcars"/.test(login), 'the served /login starts as data-theme="lcars" (the ledger grep)');
  assert.ok(/nostromo-flag-settings/.test(login), 'reads the console settings key');
  assert.ok(/documentElement\.dataset\.theme/.test(login), 'sets [data-theme] on :root');
  for (const t of THEMES) assert.ok(login.includes(`'${t}'`), `known-theme list includes ${t}`);
  assert.ok(/var t = 'lcars'/.test(login), 'falls back to lcars when nothing is persisted');
  assert.ok(!/var t = 'crt'/.test(login), 'no longer falls back to crt');
  assert.ok(/s\.console\.theme/.test(login) && /THEMES\.indexOf\(s\.console\.theme\)/.test(login), 'a persisted, known theme wins over the default');
  assert.ok(head.includes('dataset.theme'), 'theme is applied in <head>, before first paint (no flash)');
});

test('the welcome composition: FLAG BRIDGE eyebrow, NOSTROMO wordmark, purpose line, LCARS elbow frame', () => {
  assert.ok(/class="eyebrow">Flag Bridge</.test(login), 'FLAG BRIDGE eyebrow');
  assert.ok(/<h1 class="wordmark"[^>]*>NOSTROMO<\/h1>/.test(login), 'NOSTROMO wordmark as the page heading');
  assert.ok(/<h1 class="wordmark" id="wm">/.test(login) && /aria-labelledby="wm"/.test(login),
    'the welcome section is labelled by that heading');
  assert.ok(/\[data-theme="lcars"\] \.wordmark\s*\{[^}]*font-family:\s*var\(--font-display\)/.test(login), 'wordmark in the display face under LCARS');
  assert.ok(/Sign in with the Flag Bridge password to bring the fleet up\./.test(login), 'one line of purpose');
  // the elbow frame: sweep · rail · ribbon — present, LCARS-only
  for (const c of ['sweep', 'rail', 'ribbon']) {
    assert.ok(new RegExp(`class="${c}"`).test(login), `${c} element`);
    assert.ok(new RegExp(`\\[data-theme="lcars"\\] \\.${c}\\s*\\{[^}]*display:\\s*flex`).test(login), `${c} shown under LCARS`);
  }
  assert.ok(/\.sweep, \.rail, \.ribbon \{ display: none; \}/.test(login), 'frame hidden for crt/light/dark');
  assert.ok(/var\(--frame\)/.test(login) && /var\(--elbow\)/.test(login), 'frame uses the console tokens (--frame, --elbow)');
  assert.ok(/class="rail" aria-hidden="true"/.test(login), 'the decorative rail is hidden from assistive tech');
});

// ---- the REGISTRATION directive: "make the first registration screen more beautiful and a
// better experience" (operator, 2026-09-06). The controller REJECTED the previous screen by
// rendering it (registration-screens-signoff.json, ok:false, gaps L1-L6). These four tests are
// the standing guard for each gap, so a later edit cannot quietly return to a lone card in an
// empty canvas.

test('L4 — there IS a first-run experience: what this is, what happens next, how a ship gets here', () => {
  assert.ok(/<section class="welcome"/.test(login), 'a welcome section beside the form');
  assert.ok(/One console for every NOSTROMO ship\./.test(login), 'says what the Flag Bridge IS');
  assert.ok(/What happens next/.test(login), 'names what follows sign-in');
  const flow = /<ol class="flow"[^>]*>([\s\S]*?)<\/ol>/.exec(login);
  assert.ok(flow, 'the three-step first-run flow is an ordered list');
  const steps = flow[1].match(/<li\b/g) || [];
  assert.equal(steps.length, 3, `exactly three steps (got ${steps.length})`); // non-vacuity
  for (const s of ['Sign in\\.', 'Dock your first ship\\.', 'Watch the fleet\\.']) {
    assert.ok(new RegExp(`<b>${s}</b>`).test(login), `step named: ${s}`);
  }
  // the path to the FIRST ship must name the real command, the same one the console's hero uses
  assert.ok(/<code>bin\/nostromo-dock\.sh mint<\/code>/.test(login), 'names the real minting command');
  assert.ok(/DOCKING panel/.test(login), 'names the other place a code comes from');
  assert.ok(/fingerprint/.test(login), 'sets the expectation that the code is verified before it is sent');
  assert.ok(/aria-labelledby="flowhead"/.test(login), 'the flow list is labelled by its heading');
});

test('L1/L3 — the canvas is composed: a two-column stage, centred, that folds to one column', () => {
  assert.ok(/<div class="stage">/.test(login), 'the welcome + card share one composed stage');
  assert.ok(/\.stage\s*\{[^}]*grid-template-columns:\s*minmax\(0, 1\.05fr\) minmax\(320px, 460px\)/.test(login),
    'desktop: welcome column beside a bounded card column');
  assert.ok(/\.stage\s*\{[^}]*max-width:\s*1240px/.test(login), 'the stage is capped so it stays a composition, not a stretch');
  // the stripe closes the composition along the bottom AND carries the link facts at every
  // width — below 900px the rail is hidden, so this is the only place a phone learns them.
  assert.ok(/grid-template-areas:\s*"welcome card" "stripe stripe"/.test(login), 'a full-width stripe row closes the stage');
  assert.ok(/<div class="stripe">/.test(login), 'the stripe is in the markup');
  assert.ok(/class="v linkstate2"/.test(login) && /class="v hoststate2"/.test(login), 'the stripe carries the link + console facts');
  assert.ok(/@media \(max-width: 1180px\)[^@]*grid-template-areas:\s*"welcome" "card" "stripe"/.test(login), 'the stripe still spans when folded');
  assert.ok(/main\s*\{[^}]*place-items:\s*center/.test(login), 'the stage is centred in the canvas');
  assert.ok(/@media \(max-width: 1180px\)[^@]*\.stage\s*\{[^}]*grid-template-columns:\s*minmax\(0, 1fr\)/.test(login),
    '≤1180 folds to a single column');
  assert.ok(/@media \(max-width: 700px\)[^@]*\.purpose\.long \{ display: none; \}/.test(login),
    'phone drops the long prose but keeps the steps');
});

test('L5 — the rail pills are a real progress indicator (done / current / next), mirroring the flow', () => {
  const rail = /<nav class="rail"[\s\S]*?<\/nav>/.exec(login);
  assert.ok(rail, 'the rail is present');
  assert.ok(/<ol class="steps">/.test(rail[0]), 'the rail steps are an ordered list');
  // On the login screen NO step is complete yet — the honest states are current + next. The
  // `done` style stays defined because the stamper applies whatever state the flow list names.
  for (const st of ['done', 'now', 'next']) {
    assert.ok(new RegExp(`\\.rail \\.pill\\[data-state="${st}"\\]\\s*\\{`).test(login), `${st} is styled distinctly`);
  }
  assert.ok(/data-state="now"/.test(rail[0]) && /data-state="next"/.test(rail[0]), 'the rail shows a current step and steps still to come');
  // the SAME state vocabulary drives the accessible flow list, so the two can never disagree
  assert.ok(/\.flow li\[data-state="now"\]/.test(login), 'the flow list uses the same state vocabulary');
  assert.ok(/class="rail" aria-hidden="true"/.test(login), 'the rail stays a graphic echo (announced once, from the flow list)');
});

test('L6 — no undifferentiated LCARS mass: the rail blocks carry labels and live state', () => {
  assert.ok(/<div class="block"><span class="k">Link<\/span><span class="v" id="linkstate">/.test(login),
    'the block below the steps is labelled and carries a value');
  assert.ok(/location\.protocol === 'https:' \? 'TLS' : 'Local'/.test(login),
    'the link value is computed from what the page can actually observe');
  assert.ok(/<div class="grow">Nostromo<\/div>/.test(login), 'the filler carries the wordmark instead of being empty mass');
  assert.ok(/\.rail \.grow\s*\{[^}]*writing-mode:\s*vertical-rl/.test(login), 'the filler reads as a vertical brand block');
});

test('ONE canonical sequence: the card ordinal, the flow list and the rail agree — and are derived', () => {
  // The first render shipped TWO numbering systems that disagreed ON SCREEN: the card read
  // "STEP 2 OF 3" beside a flow list whose first item was "1. Sign in", because the rail and
  // the flow shared a state vocabulary but not ordinals. The mechanical gate passed that screen
  // 8/8 and never saw it. This is the assertion that would have caught it.
  const flowBlock = /<ol class="flow" id="flow"[^>]*>([\s\S]*?)<\/ol>/.exec(login);
  assert.ok(flowBlock, 'the canonical flow list is identifiable (#flow)');
  const items = [...flowBlock[1].matchAll(/<li\s+data-step="([a-z]+)"\s+data-label="([^"]+)"\s+data-state="(now|next|done)"/g)];
  assert.ok(items.length >= 3, `the canonical sequence has >=3 steps (got ${items.length})`); // non-vacuity
  const total = items.length;
  const currentIndex = items.findIndex((m) => m[3] === 'now') + 1;
  assert.ok(currentIndex > 0, 'exactly one step is the current one');

  // (a) the card's ordinal EQUALS the flow list's current-step ordinal, and its total EQUALS
  //     the number of steps — the two numbers the operator sees side by side.
  const card = /<span class="step-of" id="stepof">Step (\d+) of (\d+)<\/span>/.exec(login);
  assert.ok(card, 'the card states its step as "Step N of M"');
  assert.equal(Number(card[1]), currentIndex, 'card ordinal == flow list current-step ordinal');
  assert.equal(Number(card[2]), total, 'card total == number of steps in the canonical list');

  // (b) the sweep pill says the same thing (it is visible at the same time on desktop).
  const sweep = /<span class="swpill" id="swstep">Step (\d+) of (\d+)<\/span>/.exec(login);
  assert.ok(sweep, 'the sweep pill states the step');
  assert.equal(sweep[1], card[1], 'sweep ordinal == card ordinal');
  assert.equal(sweep[2], card[2], 'sweep total == card total');

  // (c) the rail mirrors the SAME steps in the SAME order with the SAME ordinals and labels.
  const railBlock = /<ol class="steps">([\s\S]*?)<\/ol>/.exec(login);
  assert.ok(railBlock, 'the rail steps list is identifiable');
  const pills = [...railBlock[1].matchAll(/<li class="pill [^"]*" data-step="([a-z]+)" data-state="(now|next|done)">([^<]*)<span class="ix">(\d+)<\/span>/g)];
  assert.equal(pills.length, total, `the rail has one pill per canonical step (got ${pills.length} of ${total})`);
  items.forEach((it, i) => {
    assert.equal(pills[i][1], it[1], `rail pill ${i + 1} is the same step key as flow item ${i + 1}`);
    assert.equal(pills[i][2], it[3], `rail pill ${i + 1} carries the same state as flow item ${i + 1}`);
    assert.equal(Number(pills[i][4]), i + 1, `rail pill ${i + 1} carries ordinal ${i + 1}`);
    assert.equal(pills[i][3].trim(), it[2], `rail pill ${i + 1} label matches the flow's data-label`);
  });

  // (d) and the ordinals are DERIVED at runtime from the one list, so an edit to the flow moves
  //     every visible number instead of leaving a second one behind.
  assert.ok(/function stampSteps\(\)/.test(login), 'a stamper derives the ordinals');
  assert.ok(/document\.querySelectorAll\('#flow > li'\)/.test(login), 'the stamper reads the canonical list');
  for (const target of ["querySelector\\('\\.rail \\.pill\\[data-step=", "getElementById\\('stepof'\\)", "getElementById\\('swstep'\\)"]) {
    assert.ok(new RegExp(target).test(login), `the stamper writes ${target}`);
  }
  assert.ok(/pill\.dataset\.state = li\.dataset\.state/.test(login), 'the stamper copies state from the canonical list to the rail');
});

test('the password field: show/hide toggle with state, autofocus, a primary pill, 44px targets', () => {
  assert.ok(/<input id="p" type="password"[^>]*autofocus/.test(login), 'password input autofocuses');
  assert.ok(/autocomplete="current-password"/.test(login), 'password manager hint');
  assert.ok(/id="togglepw"[^>]*aria-pressed="false"/.test(login), 'show/hide toggle starts unpressed');
  assert.ok(/aria-controls="p"/.test(login), 'toggle is bound to the field');
  assert.ok(/pw\.type = show \? 'text' : 'password'/.test(login), 'toggle flips the input type');
  assert.ok(/setAttribute\('aria-pressed', show \? 'true' : 'false'\)/.test(login), 'toggle updates aria-pressed');
  assert.ok(/this\.textContent = show \? 'Hide' : 'Show'/.test(login), 'toggle relabels Show ⇄ Hide');
  assert.ok(/class="primary" id="enter" type="submit"/.test(login), 'a primary submit button');
  assert.ok(/\[data-theme="lcars"\] \.primary\s*\{[^}]*border-radius:\s*var\(--radius-pill\)/.test(login), 'primary is a pill under LCARS');
  const targets = login.match(/min-height:\s*4[48]px/g) || [];
  assert.ok(targets.length >= 3, `≥3 rules reserve ≥44px targets (got ${targets.length})`); // input, toggle, primary
});

test('the message region never shifts the layout: reserved height, live region, expired + denied states', () => {
  assert.ok(/<div class="msg" id="msg" role="status" aria-live="polite">/.test(login), 'one live message region');
  assert.ok(/\.msg\s*\{[^}]*min-height:\s*2\.6em/.test(login), 'the region reserves two lines');
  assert.ok(/aria-describedby="msg"/.test(login), 'the input is described by the region');
  assert.ok(/Session expired — sign in to continue/.test(login), 'the expired notice text');
  assert.ok(/params\.get\('reason'\) === 'expired'/.test(login), 'reads ?reason=expired');
  assert.ok(/Access denied/.test(login), 'wrong-password error text');
  assert.ok(/setAttribute\('aria-invalid', 'true'\)/.test(login), 'wrong password marks the field invalid');
  assert.ok(/\.msg\.err\s*\{[^}]*var\(--crit\)/.test(login) && /\.msg\.note\s*\{[^}]*var\(--warn\)/.test(login), 'error + notice colours from the tokens');
});

test('`next` is preserved defensively through the login', () => {
  assert.ok(/params\.get\('next'\)/.test(login), 'reads ?next=');
  assert.ok(/location\.href = safeNext\(\)/.test(login), 'a successful login returns to next');
  assert.ok(/\? next : '\/'/.test(login), 'falls back to / when next is absent or unsafe');
  assert.ok(/\^\\\/\(\?!\[\\\/\\\\\]\)/.test(login), 'next must be a same-origin path (rejects // and /\\)');
});

test('responsive 390→1680 with no overrun: fluid wordmark, wrapping text, fluid card, dvh, tiers, reduced motion', () => {
  assert.ok(/\.wordmark\s*\{[^}]*font-size:\s*clamp\(28px,\s*6vw,\s*44px\)/.test(login), 'wordmark scales 28→44px with the viewport');
  assert.ok(/\.wordmark\s*\{[^}]*overflow-wrap:\s*anywhere/.test(login), 'wordmark can wrap, never overruns');
  assert.ok(/\.purpose\s*\{[^}]*overflow-wrap:\s*anywhere/.test(login), 'purpose line wraps');
  assert.ok(!/white-space:\s*nowrap/.test(login), 'no nowrap anywhere (the label-overrun class)');
  assert.ok(/width:\s*min\(440px,\s*calc\(100% - 32px\)\)/.test(login), 'card width min(440px, 100% - 32px)');
  assert.ok(/\.field input\s*\{[^}]*min-width:\s*0/.test(login), 'the input can shrink inside the field row');
  assert.ok(/min-height:\s*100vh/.test(login) && /min-height:\s*100dvh/.test(login), '100vh fallback + 100dvh');
  assert.ok(login.indexOf('min-height: 100vh') < login.indexOf('min-height: 100dvh'), 'fallback precedes dvh');
  assert.ok(/:focus-visible/.test(login), 'focus-visible ring');
  assert.ok(/@media \(prefers-reduced-motion: reduce\)/.test(login), 'reduced-motion honoured');
  assert.ok(/@media \(max-width: 900px\)/.test(login) && /@media \(max-width: 700px\)/.test(login), 'the ≤900 and ≤700 tiers');
  assert.ok(/@media \(max-width: 900px\)[^@]*\.rail \{ display: none; \}/.test(login), 'the rail hides on narrow (one column)');
  assert.ok(/@media \(max-width: 700px\)[^@]*\.sweep \.tag, \.ribbon \.sub \{ display: none; \}/.test(login), 'sweep tag + ribbon sub-line drop on phone');
  assert.ok(!/grid-template-rows:[^;}]*var\(--sweep-h\)/.test(login), 'the sweep row is never a fixed track');
});

test('§6 readability floor: every visible-text rule is ≥12px, in the BASE rule (no theme drops below it)', () => {
  // The gate (bin/flagbridge-gate.mjs `login_min_font_12`) measures the smallest computed
  // font-size of visible text inside `main` at ≤700px. #338 caught `.eyebrow` at 11px: the BASE
  // rule was the bug and only the LCARS override raised it, so crt failed while lcars passed.
  // This scans EVERY font-size declaration so a sibling can't regress the same way — including
  // the inverse pattern (a theme/media override shrinking a base that is fine).
  const css = login.slice(login.indexOf('<style>'), login.indexOf('</style>'));
  const decls = [...css.matchAll(/([^{}]+)\{([^}]*font-size:\s*([^;}]+)[^}]*)\}/g)].map((m) => ({
    selector: m[1].trim().replace(/\s+/g, ' '),
    size: m[3].trim(),
  }));
  assert.ok(decls.length >= 10, `scanned ≥10 font-size rules (got ${decls.length})`); // non-vacuity
  // No exceptions any more: the rail's index numerals were the one documented sub-12px case
  // (10px, excused as aria-hidden ornament) and the registration redesign raised them to 12px,
  // so EVERY font-size declaration in this file is now held to the floor.
  const tooSmall = decls
    .map((d) => ({ ...d, px: /^(\d+(?:\.\d+)?)px$/.exec(d.size)?.[1] }))
    .filter((d) => d.px !== undefined && Number(d.px) < 12);
  assert.deepEqual(tooSmall.map((d) => `${d.selector} → ${d.size}`), [], 'no visible-text rule below the 12px floor');
  // The floor is set on the BASE rule (theme-independent), not patched per theme.
  assert.ok(/\n\s*\.eyebrow \{[^}]*font-size:\s*12px/.test(login), '.eyebrow is 12px in the base rule');
  assert.ok(!/\[data-theme="[a-z]+"\] \.eyebrow \{[^}]*font-size:/.test(login), 'no theme override re-specifies the eyebrow size');
});

test('login.html links the self-hosted fonts.css and makes no third-party font request', () => {
  assert.ok(/href="\/assets\/fonts\.css"/.test(login), 'links /assets/fonts.css');
  assert.ok(head.indexOf('/assets/fonts.css') < head.indexOf('<style>'), 'fonts link precedes the styles (fallback stack paints first, woff2 swaps in)');
  assert.ok(!/fonts\.googleapis\.com/.test(login) && !/fonts\.gstatic\.com/.test(login), 'no Google Fonts request');
  assert.ok(/--font-display:'Antonio','Oswald','Arial Narrow',system-ui,sans-serif/.test(login), 'display face carries its fallback stack');
});

test('fonts.css self-hosts every Antonio 400-700 / Inter 400-600 weight the console asks for, with font-display:swap', () => {
  const faces = fontsCss.match(/@font-face\s*\{[^}]*\}/g) || [];
  assert.ok(faces.length >= 7, `scanned >=7 faces (got ${faces.length})`); // non-vacuity

  // WHY THIS ASKS "IS THE WEIGHT COVERED" RATHER THAN "IS THERE A face AT font-weight:N".
  // It used to require Antonio at STATIC 400/500/600/700 and Inter at 400/500/600 — the exact
  // declaration shape #494 removed. Antonio and Inter are VARIABLE (fvar wght 100-700 and
  // 100-900, read from the files), so one face per family carrying the axis RANGE is correct
  // and N static faces from one file is the thing to avoid. Asserting the old shape would have
  // required re-breaking it, so this asserts the PROPERTY the title claims — that weight is
  // available, self-hosted, woff2, swap — which a range satisfies and a static face also
  // satisfies. bin/check-font-no-synthetic-weights.sh owns the range-vs-static rule itself.
  const coversWeight = (face, w) => {
    const m = face.match(/font-weight:\s*(\d+)(?:\s+(\d+))?\s*;/);
    if (!m) return false;
    const lo = Number(m[1]);
    const hi = m[2] === undefined ? lo : Number(m[2]);
    return w >= lo && w <= hi;
  };
  // The icon face is a separate, deliberate static file scoped by unicode-range to the console's 32 symbol
  // codepoints; it must not be mistaken for the family's latin face.
  const isIconFace = (face) => /nostromo-flag-icons\.woff2/.test(face);

  const want = [['Antonio', 400], ['Antonio', 500], ['Antonio', 600], ['Antonio', 700], ['Inter', 400], ['Inter', 500], ['Inter', 600]];
  for (const [fam, w] of want) {
    const matches = faces.filter((x) => x.includes(`'${fam}'`) && coversWeight(x, w) && !isIconFace(x));
    assert.ok(matches.length >= 1, `${fam} ${w} is covered by a self-hosted latin face`);
    for (const f of matches) {
      assert.ok(/font-display:\s*swap/.test(f), `${fam} ${w} uses font-display:swap`);
      assert.ok(/format\('woff2'\)/.test(f), `${fam} ${w} is woff2`);
      assert.ok(/url\('\/assets\/fonts\/[^']+\.woff2'\)/.test(f), `${fam} ${w} is served from /assets/fonts/`);
    }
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
