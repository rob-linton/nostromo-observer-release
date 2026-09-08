#!/usr/bin/env node
// emit-divergences.mjs — write `divergences.json` for a mockup-vs-production round.
//
// WHY THIS EXISTS. The operator's directive is "keep comparing the mock flag bridge with the
// production flag bridge yourself, iterate until they match", and separately "instrument as much
// as you can, don't rely on model intention". Until now the only record of whether the console
// matched the mockup was a worker's prose at the end of each round, and the compliance check
// governing the directive was reading a FROZEN verdict file — it reported the directive satisfied
// at the same moment three divergences were open. `bin/check-mockup-parity-live.py` now reads the
// newest round dir and requires this file; `open` is the field that decides MET vs VIOLATED.
//
// THE POINT OF THIS SCRIPT IS THAT THE COUNTS ARE NOT TYPED BY HAND. Every item carries a
// mechanical predicate over the SERVED index.html, and the emitter refuses to write unless every
// item's declared state agrees with its predicate — in BOTH directions:
//   closed  => the predicate must PASS (an optimistic "closed" cannot shrink `open`)
//   open    => the predicate must FAIL (a stale "open" cannot inflate it either)
// So `divergences.json` can only ever describe the tree it was generated from.
//
// `by_decision` items are held open deliberately (the operator's call, not a fidelity gap) and are
// counted separately: they must never block MET, or the check can never go green even when the
// iteration is finished. Where one can be verified, it is.
//
// Usage:
//   node flagbridge/viewer/tools/emit-divergences.mjs --round 5 --out <round-dir> [--commit <sha>]
// Exit: 0 wrote the file · 1 an item's state disagrees with the tree · 2 bad usage / unreadable input.

import { readFileSync, writeFileSync, existsSync, statSync, readdirSync, mkdirSync, copyFileSync } from 'node:fs';
import { execFileSync } from 'node:child_process';
import { dirname, join, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';

const HERE = dirname(fileURLToPath(import.meta.url));
const VIEWER = resolve(HERE, '..');
const REPO = resolve(VIEWER, '..', '..');

// ---- argv -------------------------------------------------------------------------------
const argv = process.argv.slice(2);
const arg = (name) => {
  const i = argv.indexOf(name);
  return i >= 0 && i + 1 < argv.length ? argv[i + 1] : null;
};
const round = Number(arg('--round'));
const outDir = arg('--out');
// `--provenance-only` writes just the render.json sidecar for a render dir that is not a
// mockup-parity round (a capability render, say). I3 needs a commit beside the images; it does
// not need a divergence register, and writing an empty one there would be a claim nobody made.
const provenanceOnly = argv.includes('--provenance-only');
// I3 `ux-render-signoff` EXCLUDES any directory whose path contains "mockup" — correctly: a
// picture of the DESIGN must never sign off a built-surface PR, which is exactly how UI PRs
// nobody had rendered once inherited a green. But a parity round holds BOTH kinds side by side,
// and the parity dir has to keep the `console-vs-mockup-*` name that check-mockup-parity-live.py
// globs. So the LIVE renders are ALSO written to a sibling dir with no mockup token, where they
// can sign off the tree they actually show. The mockup images stay excluded, as intended.
const liveOut = arg('--live-out');
if ((!Number.isFinite(round) || round <= 0) && !provenanceOnly) {
  process.stderr.write('usage: --round <n> is required unless --provenance-only\n');
  process.exit(2);
}
if (!outDir) {
  process.stderr.write('usage: emit-divergences.mjs --round <n> --out <round-dir> [--live-out <dir>] [--commit <sha>]\n');
  process.exit(2);
}
if (!existsSync(outDir) || !statSync(outDir).isDirectory()) {
  process.stderr.write(`not a directory: ${outDir}\n`);
  process.exit(2);
}

const htmlPath = join(VIEWER, 'index.html');
const MOCKUP_PATH = join(REPO, 'PLANS', 'nostromo-flag-bridge', 'design', 'flag-bridge-console-lcars-mockup.html');
let html, appJs, nk1, mockup;
try {
  html = readFileSync(htmlPath, 'utf8');
  appJs = readFileSync(join(VIEWER, 'assets', 'app.js'), 'utf8');
  nk1 = readFileSync(join(VIEWER, 'assets', 'nk1.mjs'), 'utf8');
} catch (e) {
  process.stderr.write(`cannot read a viewer source: ${e.message}\n`);
  process.exit(2);
}
// Round 7 asks a question about the DESIGN — "does the mockup specify a slots treatment?" —
// so the mockup is an input to the register, not just the thing screenshots are compared to.
try {
  mockup = readFileSync(MOCKUP_PATH, 'utf8');
} catch (e) {
  process.stderr.write(`cannot read the design mockup: ${e.message}\n`);
  process.exit(2);
}
/** The ordered `.casc-h` headings the DESIGN specifies for the drill's data cascade. */
const mockupCascadeHeads = [...mockup.matchAll(/<div class="casc-h">([^<]*)<\/div>/g)].map((m) => m[1].trim());

/** The text of one CSS rule body, or null when the rule is absent. */
const rule = (selector) => {
  const m = new RegExp(`${selector.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')}\\{([^}]*)\\}`).exec(html);
  return m ? m[1] : null;
};

// ---- THE REGISTER -----------------------------------------------------------------------
// Each item: what it is, the state claimed, and a predicate that must agree with that state.
// `verify: null` is only legal for a by_decision item that genuinely has no mechanical form.
const ITEMS = [
  {
    id: 'severity-chip',
    surface: 'wall-sweep-rail-inbox',
    kind: 'fidelity',
    state: 'closed',
    note: 'quiet inline text, no pill box (mockup .qhead .sev)',
    verify: () => {
      const r = rule('.sev');
      return !!r && !/padding:/.test(r) && !/border-radius:/.test(r) && !/\.sev\.high\{/.test(html);
    },
  },
  {
    id: 'flag-bridge-tag',
    surface: 'wall-sweep-rail-inbox',
    kind: 'fidelity',
    state: 'closed',
    note: 'plain tracked text beside the wordmark, not a bordered box (mockup .sweep .tag)',
    verify: () => {
      const r = rule('.wordmark .tier');
      return !!r && !/border:/.test(r) && !/border-radius:/.test(r);
    },
  },
  {
    id: 'option-label-typography',
    surface: 'wall-sweep-rail-inbox',
    kind: 'fidelity',
    state: 'by_decision',
    note: 'OPERATOR DECISION 2026-09-08 (via /blockers): Inter SUPERSEDES the mockup for the LCARS small-UI. Option labels now take the BODY face (Inter), not the display face (Antonio) the mockup .opt .ol specifies — Antonio rendered janky at UI sizes (uneven stems / muddy counters, measured at deviceScaleFactor:1). The mockup uppercase is kept.',
    verify: () => {
      const r = rule('[data-theme="lcars"] .qoptlabel');
      return !!r && /font-family:var\(--font-body\)/.test(r) && /text-transform:uppercase/.test(r);
    },
  },
  {
    id: 'severity-band',
    surface: 'wall-sweep-rail-inbox',
    kind: 'fidelity',
    state: 'closed',
    note: 'severity-coloured header band; .sev takes its colour FROM the band (mockup .qhead / .qcard.high .qhead)',
    verify: () => {
      const base = rule('.qhdr');
      const lc = rule('[data-theme="lcars"] .qhdr');
      const hi = rule('[data-theme="lcars"] .qcard.high .qhdr');
      return !!base && /background:var\(--surface-raised\)/.test(base)
        && /\.qcard\.high \.qhdr\{background:var\(--crit-soft\)\}/.test(html)
        // The LCARS base head is no longer purple (operator 2026-09-07: purple marks a section
        // header, and a question card is an item inside the Fleet Inbox, not a section). What this
        // divergence tracks is that SEVERITY colours the band — so assert the high band still
        // does, and that the base head has explicitly given the purple up.
        && !!lc && !/background:var\(--accent-4\)/.test(lc)
        && !!hi && /background:var\(--crit\)/.test(hi);
    },
  },
  {
    id: 'answer-pill',
    surface: 'wall-sweep-rail-inbox',
    kind: 'fidelity',
    state: 'by_decision',
    note: 'OPERATOR DECISION 2026-09-08: Inter supersedes the mockup for the LCARS small-UI. The ANSWER pill keeps the mockup .qact .ans shape (--ok fill + uppercase) but the FACE is now the BODY face (Inter), not the display face.',
    verify: () => {
      const r = rule('[data-theme="lcars"] .qopts button');
      return !!r && /background:var\(--ok\)/.test(r) && /font-family:var\(--font-body\)/.test(r) && /text-transform:uppercase/.test(r);
    },
  },
  {
    id: 'answer-row-stacking',
    surface: 'wall-sweep-rail-inbox',
    kind: 'fidelity',
    state: 'closed',
    note: 'the ANSWER button and its ack hint sit in a ROW; .qact now overrides .qopts{flex-direction:column} (mockup .qact)',
    verify: () => {
      const r = rule('.qact');
      return !!r && /flex-direction:row/.test(r);
    },
  },
  {
    id: 'recommended-option-weight',
    surface: 'wall-sweep-rail-inbox',
    kind: 'fidelity',
    state: 'closed',
    note: 'the recommended option keeps its siblings background and is marked by a 4px inset bar (mockup .opt.rec)',
    verify: () => {
      const r = rule('.qopt:has(.rec)');
      return !!r && /box-shadow:inset 4px 0 0 var\(--ok\)/.test(r) && !/background:/.test(r) && !/border-color:/.test(r);
    },
  },
  {
    id: 'qcard-border-lcars',
    surface: 'wall-sweep-rail-inbox',
    kind: 'fidelity',
    state: 'closed',
    note: 'under LCARS the card carries no border at all, as the mockup has it; the hairline stays for crt/light/dark',
    verify: () => {
      const r = rule('[data-theme="lcars"] .qcard');
      return !!r && /border:none/.test(r);
    },
  },
  {
    id: 'qcard-top-rule',
    surface: 'wall-sweep-rail-inbox',
    kind: 'fidelity',
    state: 'closed',
    note: 'the 2px accent top rule is gone — it competed with the filled band (mockup .qcard has no border)',
    verify: () => {
      const r = rule('.qcard');
      return !!r && !/border-top:/.test(r);
    },
  },
  // ---- held open by OPERATOR DECISION, not by oversight. These must not block MET. ----
  {
    id: 'question-body-case',
    surface: 'wall-sweep-rail-inbox',
    kind: 'fidelity',
    state: 'by_decision',
    note: 'the mockup uppercases the question; we keep sentence case. Uppercase removes the word-shape cues that carry long prose, and the question is what the operator acts on. Controller agreed 2026-09-07.',
    verify: () => !/\.qtext\{[^}]*text-transform:uppercase/.test(html),
  },
  {
    id: 'card-status-vocabulary',
    surface: 'wall-sweep-rail-inbox',
    kind: 'fidelity',
    state: 'by_decision',
    note: 'live has an ACTIVE state the mockup does not; the mockup has PLAN COMPLETE / AWAITING PLAN wording. A product decision for the operator, not a fidelity gap — no mechanical form.',
    verify: null,
  },
  // ================= ROUND 6 — the drill-in + DOCK surface =================
  // Rounds 1-5 never examined these. Driving the dock flow (paste -> VERIFY) was what made
  // them decidable rather than guessed; one candidate divergence died that way (see below).
  {
    id: 'dock-button-names-ship',
    surface: 'drill-in-and-dock',
    kind: 'fidelity',
    state: 'closed',
    note: 'the mockup reads "VERIFIED — DOCK RIPLEY". Live does too — my first probe set the nickname AFTER VERIFY, and the label is computed inside the verify handler, so it had already rendered. Re-driven in the right order it reads "✓ VERIFIED — DOCK RIPLEY". A probe artefact, not a divergence.',
    verify: () => /DOCK\$\{who \? ' ' \+ who\.toUpperCase\(\) : ''\}/.test(appJs),
  },
  {
    id: 'dock-meta-order-and-pin-label',
    surface: 'drill-in-and-dock',
    kind: 'fidelity',
    state: 'closed',
    note: 'mockup: "scope control · endpoint … · pin <words>". Live now renders scope · endpoint · pin, in that order, with the "pin" label the mockup shows (was: "endpoint … · scope … · <words>", no pin label). Closed 2026-09-07.',
    verify: () => /dockMeta\.innerHTML = `<span>scope /.test(appJs) && /pin <b>\$\{esc\(r\.preview\.phrase\)\}/.test(appJs),
  },
  {
    id: 'dock-identity-fields-side-by-side',
    surface: 'drill-in-and-dock',
    kind: 'fidelity',
    state: 'closed',
    note: 'the operator asked for the two IDENTITY fields — DOCKING CODE + NICKNAME — side-by-side rather than stacked. They now share one `.dock .row2` grid row. Closed 2026-09-07.',
    verify: () => /<div class="row2">/.test(html) && /\.dock \.row2\{display:grid;grid-template-columns:minmax\(0,1fr\) minmax\(0,1fr\)/.test(html),
  },
  {
    id: 'dock-code-shown-in-full',
    surface: 'drill-in-and-dock',
    kind: 'fidelity',
    state: 'closed',
    note: 'the mockup shows the pasted code truncated ("nk1_R9x…c2f7"); live left the whole live credential on screen. After VERIFY the input now shows a truncated read-only nk1…xxxx (the real code is stashed in dataset.full and read only via codeInput(); click to re-edit). A Docking Code IS the credential, so the truncation is worth having. Closed 2026-09-07.',
    verify: () => /const truncCode = /.test(appJs) && /dockCode\.classList\.add\('codetrunc'\)/.test(appJs) && /const codeInput = /.test(appJs),
  },
  {
    id: 'dock-fingerprint-word-count',
    surface: 'drill-in-and-dock',
    kind: 'fidelity',
    state: 'mockup_stale',
    note: 'the mockup prints three words ("r1ver · anchor · delta"); the real phrase is FIVE, from the first 5 bytes of sha256(SPKI) — live prints five and is CORRECT. The mockup is the stale artefact; nothing to change in the console.',
    verify: () => /fingerprintPhrase/.test(nk1) && /preview\.phrase/.test(appJs),
  },
  {
    id: 'inbox-cap-plus-n-more',
    surface: 'drill-in-and-dock',
    kind: 'coverage',
    backlog: 'P2',
    state: 'closed',
    note: 'the mockup caps the inbox at 5 cards and adds a "+N MORE" dense strip; live now shows the first MAX_INBOX_CARDS as full cards and folds the rest into a clickable "+N more" strip (buildQmore); clicking a row expands that question. Closed 2026-09-07.',
    verify: () => /function buildQmore\(/.test(appJs) && /className = 'qmore'/.test(appJs) && /const MAX_INBOX_CARDS = /.test(appJs),
  },
  {
    id: 'drill-multi-pane-grid',
    surface: 'drill-in-and-dock',
    kind: 'fidelity',
    state: 'mockup_stale',
    note: 'the mockup draws ONE live-feed panel; live renders a selectable 1|2|3|4 tile grid (OP-7 bridge parity, driven and confirmed). Live is a superset — the mockup does not depict the capability.',
    verify: () => /function setGridCols/.test(appJs),
  },
  // ================= ROUND 7 — the CREW SLOTS block, first comparison =================
  // #425 added a block to the drill cascade that had never been compared to the design,
  // because it did not exist until that PR. Both artefacts were re-rendered at 1440 and their
  // `.casc-h` lists diffed (cascade-blocks.json in the round dir): the design specifies
  // ROSTER / BUS THROUGHPUT / TRAFFIC, live renders ROSTER / CREW SLOTS / BUS THROUGHPUT /
  // TRAFFIC. Nothing the design asks for is missing; one block it does not ask for is present.
  {
    id: 'crew-slots-block-beyond-design',
    surface: 'drill-in-and-dock',
    kind: 'superset',
    state: 'by_decision',
    note:
      'live renders a CREW SLOTS block in the drill cascade; the design specifies no slots treatment there (its cascade is ROSTER / BUS THROUGHPUT / TRAFFIC). This is not a fidelity gap to close — production exceeds the design, so whether the block stays, and whether reading a ship\'s slot inventory counts as "a console surface" under the design README\'s rule (which would earn a rail pill 05), is the operator\'s call. Escalated 2026-09-07, undecided.',
    verify: () =>
      // non-vacuity FIRST: if the design's cascade cannot be found at all, this predicate must
      // fail loudly rather than pass because it matched nothing.
      mockupCascadeHeads.length >= 3 &&
      !mockupCascadeHeads.some((h) => /slot/i.test(h)) &&
      /casc-h">Crew slots/.test(appJs),
  },
  {
    id: 'drill-centre-pane-grid-vs-single-feed',
    surface: 'drill-in-and-dock',
    kind: 'superset',
    state: 'mockup_stale',
    note:
      'RESOLVED by operator ruling (2026-09-08): "KEEP BOTH — grid default + feed alternate mode." The drill centre now carries a GRID/FEED toggle (#drillmodectl, PR-E), the same spirit as the console-home HOME/GLANCE toggle. GRID (default) is the four-pane bridge grid — selectable Cols/Rows, Zoom / A- / A+ / Fit / All / Pause, ARM CONTROL, the send box and the key row (the original-bridge capability the operator required be kept). FEED is the mockup\'s ONE curated LIVE FEED — the XO/controller pane shown full-bleed (the non-primary tiles are display:none\'d; the same live socket, so nothing is torn down). No capability is lost either way, and toggling back to GRID restores the saved columns/rows exactly. The mockup draws ONLY the single feed, so it is the stale artefact; live is the superset that also contains it. The toggle IS the mechanism the ruling asked for.',
    verify: () =>
      /function setGridCols/.test(appJs) &&
      /id="colsctl"/.test(appJs) &&
      /let drillFeed/.test(appJs) &&
      /id="drillmodectl"/.test(appJs) &&
      /#drillship\.feed-mode #shiptiles \.tile:not\(\.feed-primary\)\{display:none\}/.test(html),
  },
  {
    id: 'ship-bridge-expand-to-window',
    surface: 'drill-in-and-dock',
    kind: 'superset',
    state: 'by_decision',
    note:
      'the operator asked for "a little full screen button on the right top of the ship bridge window" that expands one ship\'s bridge to fill the app window. The mockup does not draw this control or the expanded state, so its visual treatment is a design choice, not a fidelity match: it is a quiet square in the header that fills with --accent-3 only while engaged, its icon is DRAWN in CSS because no font on this box covers U+26F6, and expanding is a layout class rather than the Fullscreen API so every control stays mounted and usable at full width. Presented for the operator, not marked closed.',
    verify: () => /bridge-expanded/.test(appJs) && /class="hexpand"/.test(html) && /body\.bridge-expanded #drillview\{position:fixed/.test(html),
  },
  {
    id: 'data-face-not-shipped',
    surface: 'wall-sweep-rail-inbox',
    kind: 'fidelity',
    state: 'closed',
    note:
      'the operator reported the deployed console reading as MUCH less legible than the mockup. Three mechanical causes, all confirmed from the files and all now fixed. (1) IBM Plex Mono was never shipped — the mockup loads four Google faces, assets/fonts held two; 400/600/700 latin are now self-hosted beside Antonio and Inter with their OFL and a SOURCES.md row carrying size + sha256 (500 is deliberately not shipped: the console asks the data face for 400, 600 from `.tlog b`, and 700 from the bare <b> figures). (2) THE STACK ORDER made it unwinnable anyway — `body` was `ui-monospace,\'IBM Plex Mono\',Menlo,monospace`, and ui-monospace always resolves, so Plex could not have been selected even once shipped; the named face now leads every stack. (3) --font-data was referenced SEVEN times and defined NONE — every use was `var(--font-data,ui-monospace,monospace)`, which is valid CSS with a fallback, so nothing ever errored and the design face was simply never selected. It is now defined in the base :root and under LCARS. Silkscreen, the CRT theme\'s display face, is shipped too and scoped to :root[data-theme="crt"] so light and dark are untouched.',
    verify: () =>
      /--font-data:'IBM Plex Mono'/.test(html) &&
      /body\{[^}]*font-family:'IBM Plex Mono',ui-monospace/.test(html) &&
      !/font-family:ui-monospace,'IBM Plex Mono'/.test(html),
  },

  {
    id: 'glyph-only-controls-have-no-font-cover',
    surface: 'drill-in-and-dock',
    kind: 'fidelity',
    state: 'closed',
    note:
      'the tile zoom control and the Zoom / Pause buttons were TYPED as U+26F6 and U+23F8, and `fc-list :charset=` returns ZERO fonts for both on this Linux box — so they painted as tofu squares in every render taken here and on any Linux client with the same coverage, and the per-tile zoom, being glyph-only, read as nothing at all. All five sites now draw the icon in CSS from borders and currentColor (the treatment the expand control already used), and the label is its own element rather than childNodes[0], which was a bare text node holding the glyph. Zero occurrences of either codepoint remain in the served app.js or index.html, comments included, which is the property the divergence check measures.',
    verify: () => !/\u26F6|\u23F8/.test(appJs) && !/\u26F6|\u23F8/.test(html) && /\.icn-frame\{border:1\.5px solid currentColor/.test(html),
  },
  // ================= ROUND 8 — the three band deltas the XO found by eye =================
  {
    id: 'drill-band-flush-left',
    surface: 'drill-in-and-dock',
    kind: 'fidelity',
    state: 'closed',
    note: 'the health dot led the drill band and pushed the name pill ~16px in; the mockup opens its band with the pill hard against the 14px padding edge. The dot moved to the TAIL of the band (order:98) rather than being deleted — same signal, no lost health state. Measured after: band x=136, padding-left 14px, first child x=150.',
    verify: () => /\.panel-h #drilldot\{[^}]*order:98\}/.test(html) && /id="drilltitle"[\s\S]{0,400}id="drilldot"/.test(html),
  },
  {
    id: 'drill-band-state-badge-demoted',
    surface: 'drill-in-and-dock',
    kind: 'fidelity',
    state: 'closed',
    note: 'the drill band opened its meta with a FILLED yellow IN FLIGHT pill; the mockup band carries no state badge at all, and the badge was the loudest thing in a row of quiet figures. Demoted to the meta\'s own weight and data face — the fact is kept, the shouting is not. Scoped to #drillsub so the WALL cards\' plan pills, which the mockup DOES draw, are untouched.',
    verify: () => /#drillsub \.plan-pill\{[^}]*background:transparent[^}]*border:none/.test(html),
  },
  {
    id: 'expand-control-band-weight',
    surface: 'drill-in-and-dock',
    kind: 'fidelity',
    state: 'closed',
    note: 'the expand control was filled with --surface-raised, making it the heaviest element on a band whose every other item is light-on-mauve. Now transparent with a hairline of the band\'s own text colour; the accent fill is reserved for ENGAGED, where weight carries meaning.',
    verify: () => {
      const r = /\[data-theme="lcars"\] \.panel-h \.hexpand\{([^}]*)\}/.exec(html);
      return !!r && /background:transparent/.test(r[1]) && !/background:var\(--surface-raised\)/.test(r[1]);
    },
  },
  {
    id: 'collapsible-right-column-blocks',
    surface: 'drill-in-and-dock',
    kind: 'superset',
    state: 'by_decision',
    note: 'the operator asked for collapsible panels that fill the freed space. The mockup draws no collapse affordance and no collapsed state, so the treatment is a design choice. SHIPPED: DOCK and FLEET LINK collapse to their bands, by an ID ALLOW-LIST because the three right-column blocks are three different shapes (a generic .panel .panel-b rule is a no-op on FLEET LINK and misses the Inbox entirely); transient, CSS-only, no node mutation. (a) ANSWERED 2026-09-07 — the operator asked for the inbox band and its collapse explicitly, so it is now the fourth region on the one mechanism; the ANSWER ALL hazard is closed in CSS (`body.inbox-collapsed #answerall{display:none}`) rather than via the `hidden` property, which renderQuestions re-sets every poll, and the head keeps its count badge so a folded inbox still says how many are waiting. STILL DEFERRED: (b) whether collapse persists — a persisted collapse hides a question across a reload; (c) whether "fill the space" means bounded growth or a true stretch, which needs align-items:start at index.html:122 changed; (d) whether a manually-collapsed FLEET LINK springs back open.',
    verify: () =>
      /const COLLAPSIBLE = \{[^}]*dock:[^}]*link:[^}]*\}/.test(appJs) &&
      /const COLLAPSIBLE = \{[^}]*inbox/.test(appJs) &&
      /body\.dock-collapsed #dockview \.panel-b\{display:none\}/.test(html) &&
      /body\.link-collapsed #rosterview #rosterlist/.test(html) &&
      /body\.inbox-collapsed #questionsview \.panel-b[^{]*\{display:none\}/.test(html) &&
      // the hazard that made the inbox the LAST region added: ANSWER ALL is a live bulk-submit
      // and must not sit above hidden cards. Closed in CSS, because the `hidden` property is
      // re-set by renderQuestions on every poll and would bring it straight back.
      /body\.inbox-collapsed #answerall[^{]*\{display:none\}/.test(html),
  },
  // ================= ROUND 9 — the XO's five observations, closed or corrected =================
  {
    id: 'aside-fills-available-space',
    surface: 'wall-sweep-rail-inbox',
    kind: 'fidelity',
    state: 'closed',
    note:
      'THREE STATES, and the third is the only one with no dead space in it. (1) Nothing grew: the column ended at its content and left ~424-999px of dead black BENEATH Fleet link. (2) FLEET LINK grew: that band closed and an identical one opened INSIDE the panel, 174px at 1440x900 with a one-node roster. (3) #492 stopped it growing, which is (1) again — "the fleet link now has dead space underneath". All three are placements of the same slack and the operator rejected each. Closed now because the resolution is not a fourth placement: the panel grows AND the rows absorb the growth ("just autosize the ships in it to expand equally"), so there is no leftover to place. STATE (4), and the correction matters more than the state. This was declared CLOSED on a measurement of the BOX -- “one-node roster 0px inside the list, six-node rows all 34px” -- and the operator then photographed the void again. Re-measured 2026-09-07 on a real console in real Chrome: the box was always right (1 ship 321.5px in a 321.5px pane; 4 ships 80.6/80.6/80.6/79.6) and the VISIBLE row was 17.3px at every N, because align-items:center centred the content inside a box that painted nothing. Closed now on the visible extent, not the bounding box: rows are basis-0 equal shares AND paint a bordered surface, so the block IS that ship share. Verified by real geometry in bin/check-fleet-link-rows-fill.mjs at N=1,2,4, which goes RED on the build this entry was previously closed against. ALSO UPDATED, separately, for the viewport lock reaching every theme: the inbox is no longer `flex:0 0 auto` — held rigid it cut the dock and the roster by 253px once the shell was locked on crt/light/dark, so it now takes the largest share and yields by scrolling its own body. STATE 5 (operator 2026-09-07, reversing STATE 4): when anything is collapsed do not let it expand to fill. No panel grows now -- the right column is TOP-PACKED, every panel at its natural height (flex:0 0 auto), stacked from the top, leftover space at the BOTTOM, and the ASIDE scrolls (overflow-y:auto) if the natural stack exceeds the viewport rather than any panel stretching. Kills the void a COLLAPSED or EMPTY inbox left (measured: collapsing the inbox on the STATE-4 build grew dock 181->336px and link 103->277px as their bodies absorbed the slack; on this build both stay put). RED->GREEN on identical inputs by bin/check-right-column-top-pack.mjs (19/3 prior, 22/0 now). STATE 6 (operator 2026-09-07, reconciling STATES 4 and 5): a screenshot of FLEET LINK small over a 469px void -- "the text with the scrollbar should expand to fill the dead space." STATE 5 was the far end of the swing. The model is between the extremes: a COLLAPSED or 0-open panel is a fixed thin header (does not stretch); an EXPANDED panel with SCROLLABLE content (FLEET LINK = roster + traffic; the inbox with cards) GROWS to fill and shares with other growers; the DOCK is a form, natural height. The inbox grows only while it holds cards and is neither collapsed nor inbox-empty, and a 0-open inbox folds to its header. Proven RED->GREEN by bin/check-right-column-expand-fill.mjs -- state 1 (inbox+dock collapsed) FLEET LINK 191->660px filling the column, and a stretching COLLAPSED panel is itself caught RED.',
    verify: () =>
      // STATE 6 — the unified model. An EXPANDED scrollable panel GROWS to fill; a COLLAPSED or
      // EMPTY one is a fixed thin header; the DOCK (a form) is natural height.
      /main\.workspace > aside\.col\{align-self:stretch;min-height:0\}/.test(html) &&
      /main\.workspace > aside\.col > #rosterview\{flex:1 1 auto;min-height:0/.test(html) &&
      /body\.has-questions:not\(\.inbox-collapsed\):not\(\.inbox-empty\) main\.workspace > aside\.col > #questionsview\{flex:1 1 auto\}/.test(html) &&
      /main\.workspace > aside\.col > #questionsview\{flex:0 0 auto/.test(html) &&
      /main\.workspace > aside\.col > #dockview\{flex:0 0 auto/.test(html) &&
      /body\.inbox-empty #questionsview \.panel-b\{display:none\}/.test(html) &&
      /#rosterview #rosterlist\{flex:1 1 auto[^}]*overflow:auto/.test(html) &&
      /\.roster li\{[^}]*flex:1 1 0[^}]*\}/s.test(html) &&
      /\.roster li\{[^}]*background:[^};]+[^}]*\}/s.test(html) &&
      /main\.workspace\{[^}]*align-items:stretch/.test(html),
  },
  {
    id: 'inbox-empty-vs-unreadable-distinct',
    surface: 'wall-sweep-rail-inbox',
    kind: 'fidelity',
    state: 'closed',
    note: 'reported as "empty and unreadable look identical because the block is absent". Measured on a live instance, the block is present in both states and the two already render differently: vouched-empty is `.qempty` / "⚑ No open questions" / badge "· 0 open" / 79px, unreadable is `.qempty unknown` / "⚑ ? No questions received — but 2 ship(s) cannot be read" / badge "· at least 0 open · 2 ship(s) unreadable" / 135px plus the server HIGH alert card. Round 9 adds the one thing that could have blurred them — a compact notice — and gates it on the strict four-part predicate so it can only ever fire on a vouched empty.',
    verify: () =>
      /body\.inbox-empty \.qempty\{padding:9px 12px/.test(html) &&
      /const inboxEmpty = badgeKnown && openCount === 0 && alerts\.length === 0 && r\.cards\.length === 0/.test(appJs) &&
      /class="qempty unknown"/.test(appJs),
  },
  {
    id: 'rail-filler-state-linked-fill',
    surface: 'wall-sweep-rail-inbox',
    kind: 'fidelity',
    state: 'closed',
    note: 'reported: the decorative pill under DOCK 04 renders filled lavender with the aside expanded and dark when collapsed — one element, two fills, across a state change that should not touch it. Measured with frames that CAN show it (the r9 crops were 1006px of the aside, so the rail was outside all five): `.lc-grow` is rgb(102,68,102) at y=325 h=297 with opacity 1 and no filter in BOTH states, and every one of the rail\'s ten children matches on height and background across the two. The rail is position:sticky at a viewport-derived height, so the aside state cannot reach it. Likely source of the reading: DOCK 04 itself is --accent-2 light lavender and the filler immediately beneath it is --accent-4 dark mauve, so "the pill under DOCK 04" resolves to a different shape depending on the frame — both are present, adjacent, in every state.',
    verify: () => /\[data-theme="lcars"\] \.lc-grow\{flex:1;background:var\(--accent-4\)/.test(html) && !/lc-grow[^{]*\{[^}]*\}\s*[\s\S]{0,200}(collapsed|inbox-empty)[^{]*\.lc-grow/.test(html),
  },
  {
    id: 'traffic-log-kind-emphasis',
    surface: 'drill-in-and-dock',
    kind: 'fidelity',
    state: 'open',
    note:
      'surfaced by round 7 while diffing the cascade for the slots block. BOTH mockups draw TRAFFIC as uniform faint text ("git_push  main ← #6930"); live adds `.tlog b{font-weight:600}` and wraps the event kind, so the kind reads as a bold column. A real difference in a block neither of us had examined.',
    verify: () => !/\.tlog b\{/.test(html),
  },
];

// ---- enforce: every declared state must agree with the tree -------------------------------
const problems = [];
for (const it of provenanceOnly ? [] : ITEMS) {
  if (!['open', 'closed', 'by_decision', 'mockup_stale'].includes(it.state)) {
    problems.push(`${it.id}: unknown state "${it.state}"`);
    continue;
  }
  // A SUPERSET item says live renders something the design never specifies. There is no design
  // to match, so "closed" cannot be true of it — and "closed" is exactly the quiet disposal the
  // operator ruled out when this kind was introduced: production exceeding the design is their
  // call to make, not a gap for the worker to declare shut.
  if (it.kind === 'superset' && it.state === 'closed') {
    problems.push(`${it.id}: a superset item cannot be "closed" — the design specifies nothing to match. Use by_decision (the operator's call) or mockup_stale (the design is the stale artefact).`);
    continue;
  }
  if (it.verify == null) {
    if (it.state !== 'by_decision') problems.push(`${it.id}: only a by_decision item may have no predicate`);
    continue;
  }
  let ok;
  try {
    ok = !!it.verify();
  } catch (e) {
    problems.push(`${it.id}: predicate threw (${e.message})`);
    continue;
  }
  if (it.state === 'closed' && !ok) problems.push(`${it.id}: declared CLOSED but the tree does not show it — refusing to under-count 'open'`);
  if (it.state === 'open' && ok) problems.push(`${it.id}: declared OPEN but the tree already shows it closed — the register is stale`);
  if (it.state === 'by_decision' && !ok) problems.push(`${it.id}: held by_decision, but the tree no longer matches that decision`);
  // `mockup_stale` says the MOCKUP is the wrong artefact and LIVE is right, so live must still
  // be in the state we claim — otherwise the label is just an excuse for a divergence.
  if (it.state === 'mockup_stale' && !ok) problems.push(`${it.id}: called mockup_stale, but live is not in the state that claim rests on`);
}

if (problems.length) {
  process.stderr.write('REFUSING TO EMIT — the register disagrees with the tree:\n');
  for (const p of problems) process.stderr.write(`  - ${p}\n`);
  // NOTE: exit on its OWN statement. `stderr.write(...) || process.exit(1)` would not fire —
  // write() returns a truthy value, which is exactly the unfailable-check bug this file guards.
  process.exit(1);
}

// ---- counts are DERIVED from the register, never typed ------------------------------------
const count = (s) => ITEMS.filter((i) => i.state === s).length;
// PER-SURFACE breakdown. A single `open` spanning two surfaces is how "it matches" became
// untrue before: rounds 1-5 covered the wall/sweep/rail/inbox, round 6 the drill-in and DOCK.
// Within a surface, FIDELITY (does what is built match?) and COVERAGE (is what the design
// specifies built at all?) are counted apart, because they are different questions and only
// the first one converged.
// A third kind joined in round 7: SUPERSET, where live renders something the design does not
// specify at all. It is neither a fidelity gap nor a coverage gap, and bucketing it as
// "fidelity" by falling through a default would make `fidelity_converged` mean the wrong thing.
const KIND_BUCKET = { coverage: 'open_coverage', superset: 'open_superset', fidelity: 'open_fidelity' };
const surfaces = {};
for (const it of ITEMS) {
  const s = (surfaces[it.surface] ||= { open: 0, open_fidelity: 0, open_coverage: 0, open_superset: 0, closed: 0, by_decision: 0, mockup_stale: 0 });
  s[it.state] += 1;
  if (it.state === 'open') {
    const bucket = KIND_BUCKET[it.kind];
    if (!bucket) {
      process.stderr.write(`REFUSING TO EMIT — ${it.id}: unknown kind "${it.kind}", which would be miscounted\n`);
      process.exit(1);
    }
    s[bucket] += 1;
  }
}
for (const s of Object.values(surfaces)) s.fidelity_converged = s.open_fidelity === 0;
let commit = arg('--commit');
if (!commit) {
  try {
    commit = execFileSync('git', ['-C', REPO, 'rev-parse', '--short', 'HEAD'], { encoding: 'utf8' }).trim();
  } catch {
    commit = 'unknown';
  }
}

const payload = {
  round,
  commit,
  generated_at: new Date().toISOString(),
  // `open` is the field bin/check-mockup-parity-live.py reads. It is the TOTAL across surfaces
  // and both kinds: an unbuilt design row is as much "they do not match yet" as a wrong colour.
  open: count('open'),
  closed: count('closed'),
  by_decision: count('by_decision'),
  mockup_stale: count('mockup_stale'),
  surfaces,
  emitted_by: 'flagbridge/viewer/tools/emit-divergences.mjs',
  verified_against: 'flagbridge/viewer/index.html',
  items: ITEMS.map(({ id, surface, kind, state, note, backlog }) => ({ id, surface, kind, state, note, ...(backlog ? { backlog } : {}) })),
};

const dest = join(outDir, 'divergences.json');
if (!provenanceOnly) writeFileSync(dest, JSON.stringify(payload, null, 1) + '\n');

// ---- PROVENANCE sidecar (#405's shape) -----------------------------------------------------
// I3 `ux-render-signoff` signs a render off only if it records WHICH COMMIT it shows. Images
// alone prove nothing: a PNG on disk cannot say whether it is the merged tree or a worktree the
// author never pushed. #405 made `overflow-audit.mjs` record it; this does the same for the
// mockup-parity rounds, including #405's honest part — `dirty`. A render taken over uncommitted
// edits shows HEAD PLUS something nobody else can reconstruct, so recording the sha alone would
// let it be read as "this is what <sha> looks like", which is the wrong subject.
const git = (...a) => {
  try {
    return execFileSync('git', ['-C', REPO, ...a], { encoding: 'utf8', stdio: ['ignore', 'pipe', 'ignore'] }).trim();
  } catch {
    return null;
  }
};
const full = git('rev-parse', 'HEAD');
const dirty = git('status', '--porcelain');
const images = readdirSync(outDir).filter((f) => /\.(png|jpe?g|webp)$/i.test(f)).sort();
const prov = {
  tool: 'flagbridge/viewer/tools/emit-divergences.mjs',
  generated_at: payload.generated_at,
  commit: full,
  short: full ? full.slice(0, 7) : null,
  branch: git('rev-parse', '--abbrev-ref', 'HEAD'),
  dirty: dirty == null ? null : dirty.length > 0,
  dirty_note: dirty && dirty.length > 0
    ? 'RENDERED OVER UNCOMMITTED EDITS — these images show HEAD plus changes not in any commit'
    : null,
  round,
  images,
  note: 'Provenance for the images beside this file. I3 ux-render-signoff reads a commit from a json here.',
};
writeFileSync(join(outDir, 'render.json'), JSON.stringify(prov, null, 1) + '\n');

if (liveOut) {
  mkdirSync(liveOut, { recursive: true });
  const live = images.filter((f) => f.startsWith('live-'));
  for (const f of live) copyFileSync(join(outDir, f), join(liveOut, f));
  writeFileSync(join(liveOut, 'render.json'), JSON.stringify({ ...prov, images: live,
    note: 'LIVE console renders only (no mockup pictures), so I3 ux-render-signoff can bind them to a commit. The matched pair, including the mockup side, is in the console-vs-mockup-* dir of the same round.',
    pair_dir: outDir }, null, 1) + '\n');
  process.stdout.write(`wrote ${liveOut}\n  ${live.length} LIVE image(s) + render.json (no mockup token in the path)\n`);
}

if (!provenanceOnly) process.stdout.write(`wrote ${dest}\n  open=${payload.open} closed=${payload.closed} by_decision=${payload.by_decision} (commit ${commit})\n`);
process.stdout.write(`wrote ${join(outDir, 'render.json')}\n  ${images.length} image(s) bound to ${prov.short}${prov.dirty ? ' [DIRTY TREE]' : ''}\n`);
