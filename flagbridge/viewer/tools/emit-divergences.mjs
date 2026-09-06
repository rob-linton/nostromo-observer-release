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
let html, appJs, nk1;
try {
  html = readFileSync(htmlPath, 'utf8');
  appJs = readFileSync(join(VIEWER, 'assets', 'app.js'), 'utf8');
  nk1 = readFileSync(join(VIEWER, 'assets', 'nk1.mjs'), 'utf8');
} catch (e) {
  process.stderr.write(`cannot read a viewer source: ${e.message}\n`);
  process.exit(2);
}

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
    state: 'closed',
    note: 'option LABELS in the display face, uppercase; the effect line stays body face (mockup .opt .ol / .od)',
    verify: () => {
      const r = rule('[data-theme="lcars"] .qoptlabel');
      return !!r && /font-family:var\(--font-display\)/.test(r) && /text-transform:uppercase/.test(r);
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
        && !!lc && /background:var\(--accent-4\)/.test(lc)
        && !!hi && /background:var\(--crit\)/.test(hi);
    },
  },
  {
    id: 'answer-pill',
    surface: 'wall-sweep-rail-inbox',
    kind: 'fidelity',
    state: 'closed',
    note: 'ANSWER is the mockup pill: --ok fill, display face, uppercase (mockup .qact .ans)',
    verify: () => {
      const r = rule('[data-theme="lcars"] .qopts button');
      return !!r && /background:var\(--ok\)/.test(r) && /font-family:var\(--font-display\)/.test(r) && /text-transform:uppercase/.test(r);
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
    state: 'open',
    note: 'mockup: "scope control · endpoint 10.0.0.12:8921 · pin <words>". Live: "endpoint … · scope … · <words>" — same three facts, different order, and the fingerprint words carry no "pin" label.',
    verify: () => /dockMeta\.textContent = `scope /.test(appJs) && /· pin \$\{/.test(appJs),
  },
  {
    id: 'dock-identity-fields-side-by-side',
    surface: 'drill-in-and-dock',
    kind: 'fidelity',
    state: 'open',
    note: 'mockup puts NICKNAME and ENDPOINT in one row; live stacks them (nickname above, endpoint inside the verified panel).',
    verify: () => /dock-idrow/.test(html),
  },
  {
    id: 'dock-code-shown-in-full',
    surface: 'drill-in-and-dock',
    kind: 'fidelity',
    state: 'open',
    note: 'the mockup shows the pasted code truncated ("nk1_R9x…c2f7"); live leaves the whole live credential on screen. Cosmetic in the mockup, but a Docking Code IS the credential, so the truncation is worth having.',
    verify: () => /elideCode|truncateCode|maskDockCode/.test(appJs),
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
    state: 'open',
    note: 'the mockup caps the inbox at 5 cards and adds a "+N MORE" dense strip; live renders every card. The design README tracks this as a P2 backlog row — scheduled, not missed, but still a difference the operator would see.',
    verify: () => /qmore|\+\$\{[^}]*\} more/i.test(appJs),
  },
  {
    id: 'drill-multi-pane-grid',
    surface: 'drill-in-and-dock',
    kind: 'fidelity',
    state: 'mockup_stale',
    note: 'the mockup draws ONE live-feed panel; live renders a selectable 1|2|3|4 tile grid (OP-7 bridge parity, driven and confirmed). Live is a superset — the mockup does not depict the capability.',
    verify: () => /function setGridCols/.test(appJs),
  },
];

// ---- enforce: every declared state must agree with the tree -------------------------------
const problems = [];
for (const it of provenanceOnly ? [] : ITEMS) {
  if (!['open', 'closed', 'by_decision', 'mockup_stale'].includes(it.state)) {
    problems.push(`${it.id}: unknown state "${it.state}"`);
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
const surfaces = {};
for (const it of ITEMS) {
  const s = (surfaces[it.surface] ||= { open: 0, open_fidelity: 0, open_coverage: 0, closed: 0, by_decision: 0, mockup_stale: 0 });
  s[it.state] += 1;
  if (it.state === 'open') s[it.kind === 'coverage' ? 'open_coverage' : 'open_fidelity'] += 1;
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
