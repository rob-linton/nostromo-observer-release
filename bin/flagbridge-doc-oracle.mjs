#!/usr/bin/env node
// bin/flagbridge-doc-oracle.mjs — the DOC-VS-CODE oracle: docs that claim a shipped state
// are checked against the TREE, never against another doc.
//
// The instance that motivated it: flagbridge/viewer/README.md said the headless NDJSON
// renderer and "the pause/focus/grid machinery" were "reused from bridge/viewer/ (wired in
// S5.4+)" when those identifiers appeared NOWHERE in flagbridge/viewer — and MASTER_PLAN
// ledger row [S5.4] was marked SHIPPED on that basis. A doc overclaim inherited as a green
// tick. Since #343 the claim became PARTLY true, which is harder to falsify by eye than
// when it was plainly false — exactly the class a machine should own.
//
// FOUR states, because two would launder the interesting ones:
//   TRUE          every artifact the claim names resolves in the tree
//   PARTIAL       some resolve, some do not  (never rounded up to pass)
//   FALSE         none resolve
//   UNVERIFIABLE  the sentence asserts a shipped state but names NOTHING checkable
//                 ("the pause/focus/grid machinery ... is reused") — it cannot earn a tick
// `failing` = PARTIAL + FALSE + UNVERIFIABLE: none of them is "proven true".
//
// SCOPE IS THE WHOLE TRICK. A claim in flagbridge/viewer/README.md is verified inside
// flagbridge/viewer/ — repo-wide would let `ndjEventToLines` pass trivially from
// bridge/viewer/, which is the very thing the README was wrong about. A sentence that names
// an explicit path (`bridge/viewer/assets/app.js`) verifies its identifiers THERE too, so a
// correctly-attributed cross-reference is not a false positive.
//
// Docs are never searched for evidence (`.md` is excluded from every lookup): doc-checked
// -against-doc is circular, and is how [S5.4] went green in the first place.
//
// Non-vacuity: `checked` counts claims actually extracted and resolved; 0 is a LOUD failure.
// A built-in self-test feeds the extractor synthetic docs whose answers are known and fails
// if it cannot tell them apart — an extractor that matches nothing must never read as clean.

import { existsSync, mkdtempSync, readFileSync, readdirSync, rmSync, statSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { dirname, join, relative, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';

const HERE = dirname(fileURLToPath(import.meta.url));
const REPO = resolve(HERE, '..');

/** Doc trees whose prose asserts things about the code beside them. */
const DOC_ROOTS = ['flagbridge', 'bridge', 'broker', 'term', 'nostromo-headless', 'nostromo-wire', 'console-auth'];
// CLAUDE.md is operator doctrine (instructions, not assertions about its own tree) and is
// deliberately not audited here — it would drown the signal in imperative prose.
const ROOT_DOCS = ['README.md', 'ARCHITECTURE.md', 'QUICKSTART.md', 'SECURITY.md', 'DEPLOY.md'];
const SKIP_DIRS = new Set(['.git', 'node_modules', 'target', 'build', 'dist', '.dart_tool', 'reports', 'PLANS', 'flagxo-home']);
/** Files searched for EVIDENCE. `.md` is deliberately absent — code is the only oracle. */
const CODE_EXT = new Set(['.rs', '.js', '.mjs', '.cjs', '.ts', '.dart', '.py', '.sh', '.html', '.css', '.toml', '.json', '.yaml', '.yml', '.swift', '.cc', '.h']);

/** Asserts a state that already exists. Future/negated forms are excluded below. */
const CLAIM_RE = /\b(implemented|wired|reused|enforced|shipped|ships|serves?|exposes?|provides?|supports?|hooked up|in place|is used|are used|already|now carries|carries|lands|landed)\b/i;
/** Anything hypothetical, negated or aspirational is NOT a claim of current state. */
const NON_CLAIM_RE = /\b(not yet|never|no longer|todo|planned|future|will be|would|should|once |when |if |pending|absent|missing|does not|doesn't|don't|cannot|can't|instead of|rather than|deliberately absent|to be)\b/i;

const isDir = (p) => {
  try {
    return statSync(p).isDirectory();
  } catch {
    return false;
  }
};

function walk(dir, out = [], pred = () => true) {
  let entries = [];
  try {
    entries = readdirSync(dir, { withFileTypes: true });
  } catch {
    return out;
  }
  for (const e of entries) {
    if (e.name.startsWith('.') && e.name !== '.nostromo-review-agent') continue;
    const p = join(dir, e.name);
    if (e.isDirectory()) {
      if (SKIP_DIRS.has(e.name)) continue;
      walk(p, out, pred);
    } else if (pred(p)) out.push(p);
  }
  return out;
}

/** Every doc whose claims we audit. */
function docFiles() {
  const docs = [];
  for (const r of DOC_ROOTS) {
    const d = join(REPO, r);
    if (isDir(d)) walk(d, docs, (p) => p.endsWith('.md'));
  }
  for (const f of ROOT_DOCS) {
    const p = join(REPO, f);
    if (existsSync(p)) docs.push(p);
  }
  return docs;
}

/** Code text of a scope, concatenated once and cached. `.md` is never included. */
const scopeCache = new Map();
function scopeText(absDir) {
  if (scopeCache.has(absDir)) return scopeCache.get(absDir);
  let text = '';
  if (isDir(absDir)) {
    for (const f of walk(absDir, [], (p) => CODE_EXT.has(p.slice(p.lastIndexOf('.'))))) {
      try {
        text += readFileSync(f, 'utf8') + '\n';
      } catch {
        /* unreadable file contributes nothing */
      }
    }
  }
  scopeCache.set(absDir, text);
  return text;
}

/** Classify a backticked span into a checkable artifact, or null if it is just prose. */
function classify(raw) {
  const t = raw.trim().replace(/[.,;:]$/, '');
  if (!t || /\s/.test(t)) {
    // A multi-word span is prose unless it looks like a command (`node --test x`).
    const flag = t.match(/(^|\s)(--[a-z][\w-]+)/);
    return flag ? { name: flag[2], kind: 'flag' } : null;
  }
  if (/^--?[A-Za-z]/.test(t)) return { name: t, kind: 'flag' };
  if (/^[A-Z][A-Z0-9_]{2,}$/.test(t)) return { name: t, kind: 'env' };
  if (t.startsWith('/') && /^\/[a-z0-9/:{}._*-]+$/i.test(t)) return { name: t, kind: 'endpoint' };
  // A `~/...` or absolute /home/... span is a RUNTIME location on a box, not an artifact
  // in this tree — not checkable here (and not a defect when absent).
  if (/^~|^\/(home|usr|etc|var|opt)\//.test(t)) return null;
  if (t.includes('/') || /\.(rs|js|mjs|ts|dart|py|sh|html|css|toml|json|md)$/.test(t)) return { name: t.replace(/\/$/, ''), kind: 'path' };
  const id = t.replace(/\(\)$/, '');
  if (/^[A-Za-z_][A-Za-z0-9_]*$/.test(id) && id.length > 2) return { name: id, kind: 'identifier' };
  return null;
}

/** Resolve one artifact inside the claim's scopes. Paths resolve on disk; everything else
 *  must appear in the scope's CODE (never in a .md). */
function resolveArtifact(a, scopes) {
  if (a.kind === 'path') {
    for (const s of scopes) {
      const p = join(s, a.name);
      if (existsSync(p)) return { found: true, where: relative(REPO, p) };
    }
    const direct = join(REPO, a.name);
    if (existsSync(direct)) return { found: true, where: relative(REPO, direct) };
    // A partial path (`xterm.css`, or `assets/ranking.mjs` cited from a root doc) resolves
    // against any file whose full path ends with it. Scoped lookups run first.
    for (const s of [...scopes, REPO]) {
      const hit = walk(s, [], (f) => f.endsWith('/' + a.name))[0];
      if (hit) return { found: true, where: relative(REPO, hit) };
    }
    return { found: false, where: null };
  }
  for (const s of scopes) {
    if (scopeText(s).includes(a.name)) return { found: true, where: relative(REPO, s) + '/ (code)' };
  }
  return { found: false, where: null };
}

/** Pull claims out of one doc. A line is a claim if it (or the heading it sits under)
 *  asserts a shipped state; bullets inherit their section heading, which is how the
 *  motivating instance reads ("## What is reused ... (wired in S5.4+)" + bullets). */
export function extractClaims(text, docRel) {
  const lines = text.split('\n');
  const claims = [];
  let heading = '';
  let headingClaims = false;
  let headingLine = 0;
  let inFence = false;
  for (let i = 0; i < lines.length; i++) {
    const line = lines[i];
    if (/^\s*```/.test(line)) {
      inFence = !inFence;
      continue;
    }
    if (inFence) continue;
    const h = line.match(/^\s{0,3}#{1,6}\s+(.*)$/);
    if (h) {
      heading = h[1].trim();
      headingLine = i + 1;
      headingClaims = CLAIM_RE.test(heading) && !NON_CLAIM_RE.test(heading);
      continue;
    }
    const isBullet = /^\s*[-*+]\s+/.test(line);
    const selfClaims = CLAIM_RE.test(line) && !NON_CLAIM_RE.test(line);
    // A bullet under a claiming heading inherits the claim; any line may claim on its own.
    const inherits = isBullet && headingClaims && !NON_CLAIM_RE.test(line);
    if (!selfClaims && !inherits) continue;
    const spans = [...line.matchAll(/`([^`]+)`/g)].map((m) => m[1]);

    const artifacts = [];
    const seen = new Set();
    for (const s of spans) {
      const a = classify(s);
      if (a && !seen.has(a.name)) {
        seen.add(a.name);
        artifacts.push(a);
      }
    }
    // Prose with a claim verb but nothing CHECKABLE named is not auditable (backticks
    // around `405` or `NO SHIPS DOCKED` are formatting, not artifacts). Only a bullet
    // under a claiming heading counts as an UNVERIFIABLE shipped-state assertion.
    if (!artifacts.length && !inherits) continue;
    claims.push({
      doc: docRel,
      line: i + 1,
      section: heading || null,
      section_line: heading ? headingLine : null,
      via: selfClaims ? 'sentence' : 'heading',
      text: line.trim().slice(0, 200),
      artifacts,
    });
  }
  return claims;
}

/** Scopes a claim is verified in: the doc's own component, plus any explicit path it names
 *  (so a correctly-attributed cross-reference to bridge/viewer is not a false positive). */
function scopesFor(claim, docAbsDir) {
  const scopes = [docAbsDir];
  // Walk up to the component root (the dir holding the doc, and its parent if the doc is
  // in a subdir like flagbridge/viewer) so `assets/x.js` and crate-level ids both resolve.
  const parent = dirname(docAbsDir);
  if (parent.startsWith(REPO) && parent !== REPO) scopes.push(parent);
  for (const a of claim.artifacts) {
    if (a.kind !== 'path') continue;
    const p = join(REPO, a.name);
    const d = isDir(p) ? p : dirname(p);
    if (d.startsWith(REPO) && isDir(d) && !scopes.includes(d)) scopes.push(d);
  }
  return scopes;
}

function stateOf(resolved) {
  if (!resolved.length) return 'UNVERIFIABLE';
  const found = resolved.filter((r) => r.found).length;
  if (found === resolved.length) return 'TRUE';
  if (found === 0) return 'FALSE';
  return 'PARTIAL';
}

/** Prove the extractor + resolver can tell truth from overclaim, on synthetic docs whose
 *  answers are known. An extractor that matches nothing must never read as clean. */
function selfTest() {
  // An ISOLATED scope: the oracle's own source contains these fixture strings, so scoping
  // the self-test at bin/ made the "bogus" identifier resolve TRUE. Caught by this test.
  const box = mkdtempSync(join(tmpdir(), 'doc-oracle-selftest-'));
  writeFileSync(join(box, 'code.js'), 'export function presentIdentifier() { return 1; }\n');
  const cases = [
    { name: 'true_claim', text: '## What is wired\n\n- The renderer (`presentIdentifier`) is implemented.\n', expect: 'TRUE', scope: box },
    { name: 'false_claim', text: '## What is wired\n\n- The engine (`absentIdentifier`) is implemented.\n', expect: 'FALSE', scope: box },
    { name: 'partial_claim', text: '## What is wired\n\n- Both (`presentIdentifier`/`absentIdentifier`) are reused.\n', expect: 'PARTIAL', scope: box },
    { name: 'unverifiable_claim', text: '## What is reused (wired in S5.4+)\n\n- The pause/focus/grid machinery.\n', expect: 'UNVERIFIABLE', scope: box },
    { name: 'future_not_a_claim', text: '## Plans\n\n- The engine (`absentIdentifier`) will be implemented.\n', expect: null, scope: box },
  ];
  const failures = [];
  for (const c of cases) {
    const claims = extractClaims(c.text, `selftest/${c.name}.md`);
    if (c.expect === null) {
      if (claims.length) failures.push(`${c.name}: a future/negated line was extracted as a claim`);
      continue;
    }
    if (!claims.length) {
      failures.push(`${c.name}: extracted NOTHING (expected ${c.expect})`);
      continue;
    }
    const cl = claims[claims.length - 1];
    const resolved = cl.artifacts.map((a) => ({ ...a, ...resolveArtifact(a, [c.scope]) }));
    const got = stateOf(resolved);
    if (got !== c.expect) failures.push(`${c.name}: expected ${c.expect}, got ${got}`);
  }
  try {
    rmSync(box, { recursive: true, force: true });
  } catch {
    /* ignore */
  }
  scopeCache.delete(box);
  return { ok: failures.length === 0, failures };
}

export function runDocOracle() {
  const st = selfTest();
  const docs = docFiles();
  const results = [];
  for (const abs of docs) {
    let text;
    try {
      text = readFileSync(abs, 'utf8');
    } catch {
      continue;
    }
    const rel = relative(REPO, abs);
    const dir = dirname(abs);
    for (const claim of extractClaims(text, rel)) {
      const scopes = scopesFor(claim, dir);
      const resolved = claim.artifacts.map((a) => ({ ...a, ...resolveArtifact(a, scopes) }));
      const state = stateOf(resolved);
      results.push({
        ...claim,
        artifacts: resolved,
        scopes: scopes.map((s) => relative(REPO, s) || '.'),
        state,
        missing: resolved.filter((r) => !r.found).map((r) => r.name),
      });
    }
  }
  const by = (s) => results.filter((r) => r.state === s);
  const failing = results.filter((r) => r.state !== 'TRUE');
  return {
    checked: results.length,
    docs_scanned: docs.length,
    selftest: st,
    counts: { TRUE: by('TRUE').length, PARTIAL: by('PARTIAL').length, FALSE: by('FALSE').length, UNVERIFIABLE: by('UNVERIFIABLE').length },
    failing: failing.map((r) => `${r.doc}:${r.line}`),
    results,
  };
}

if (import.meta.url === `file://${process.argv[1]}`) {
  const r = runDocOracle();
  const only = process.argv[2];
  for (const x of r.results) {
    if (x.state === 'TRUE' && only !== '--all') continue;
    if (only && only !== '--all' && !x.doc.includes(only)) continue;
    console.log(`  ${x.state.padEnd(12)} ${x.doc}:${x.line}  ${x.missing.length ? `missing[${x.missing.join(',')}]` : ''}`);
    console.log(`      ${x.text}`);
  }
  console.log(`\nselftest: ${r.selftest.ok ? 'ok' : 'FAILED — ' + r.selftest.failures.join('; ')}`);
  console.log(`docs=${r.docs_scanned} checked=${r.checked} ${JSON.stringify(r.counts)}`);
  console.log(`failing=${r.failing.length}`);
  process.exit(r.checked === 0 || !r.selftest.ok ? 1 : 0);
}
