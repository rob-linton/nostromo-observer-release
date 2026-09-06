// node --test coverage for tools/emit-divergences.mjs — the mockup-vs-production register.
//
// WHY THIS FILE EXISTS. The register is the machine that answers "are they the same yet?", and
// `bin/check-mockup-parity-live.py` turns its `open` count straight into MET or VIOLATED. So the
// register's REFUSALS are load-bearing: they are what stops a round from reporting parity it has
// not got. Until now nothing tested them — the guards were exercised by hand each round and
// nothing would have noticed if one stopped firing. A guard that silently stops guarding is the
// worst failure this repo has (a check that reports success exactly when it has stopped working),
// so the refusals are pinned here.
//
// Each mutation case COPIES the emitter to a sibling filename inside tools/ before editing it —
// the script resolves the viewer and the repo from its own location, so a copy under /tmp reads
// `/index.html` and dies with the wrong error, which looks like a passing guard but is not.
// Every case also asserts its mutation actually landed, because a `replace` that matched nothing
// leaves the file unchanged and the run then measures the honest emitter, not the broken one.

import test from 'node:test';
import assert from 'node:assert/strict';
import { spawnSync } from 'node:child_process';
import { mkdtempSync, mkdirSync, readFileSync, writeFileSync, rmSync, existsSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';

const HERE = dirname(fileURLToPath(import.meta.url));
const TOOLS = join(HERE, '..', 'tools');
const EMITTER = join(TOOLS, 'emit-divergences.mjs');

const runEmitter = (script, outDir) =>
  spawnSync(process.execPath, [script, '--round', '99', '--out', outDir], { encoding: 'utf8' });

/** Run a MUTATED copy of the emitter from inside tools/, so its path resolution still works. */
function withMutation(mutate, fn) {
  const copy = join(TOOLS, `_test-divergences-${process.pid}-${Math.random().toString(36).slice(2)}.mjs`);
  const out = mkdtempSync(join(tmpdir(), 'divergences-test-'));
  try {
    const original = readFileSync(EMITTER, 'utf8');
    const mutated = mutate(original);
    assert.notEqual(mutated, original, 'the mutation did not land — this case would have tested the honest emitter');
    writeFileSync(copy, mutated);
    return fn(runEmitter(copy, out), out);
  } finally {
    rmSync(copy, { force: true });
    rmSync(out, { recursive: true, force: true });
  }
}

/** Rewrite the `state:` of one item, addressed by its id. */
const setState = (id, next) => (src) => {
  const i = src.indexOf(`id: '${id}'`);
  assert.ok(i > 0, `no register item with id ${id}`);
  const j = src.indexOf("state: '", i);
  const k = src.indexOf("'", j + 8);
  return src.slice(0, j) + `state: '${next}'` + src.slice(k + 1);
};

test('the honest register emits, and its per-surface counts do not conflate', () => {
  const out = mkdtempSync(join(tmpdir(), 'divergences-ok-'));
  try {
    const r = runEmitter(EMITTER, out);
    assert.equal(r.status, 0, `emitter refused the unmodified tree:\n${r.stderr}`);
    const reg = JSON.parse(readFileSync(join(out, 'divergences.json'), 'utf8'));

    // Non-vacuity: a register with no items would satisfy every assertion below trivially.
    assert.ok(Array.isArray(reg.items) && reg.items.length >= 10, 'the register must actually carry items');
    assert.ok(Object.keys(reg.surfaces).length >= 2, 'at least two surfaces, or per-surface scoping proves nothing');

    // The whole point of scoping: each surface's counts come from its OWN items. A single
    // `open: 0` spanning two surfaces is how "it matches" became untrue before round 6.
    for (const [name, s] of Object.entries(reg.surfaces)) {
      const mine = reg.items.filter((i) => i.surface === name);
      for (const state of ['open', 'closed', 'by_decision', 'mockup_stale']) {
        assert.equal(s[state], mine.filter((i) => i.state === state).length, `${name}.${state} must count only ${name}'s items`);
      }
      assert.equal(s.open, s.open_fidelity + s.open_coverage + s.open_superset, `${name}: every open item lands in exactly one kind bucket`);
      assert.equal(s.fidelity_converged, s.open_fidelity === 0, `${name}: convergence is derived, not asserted`);
    }
    // Totals are the sum of the surfaces, so the roll-up can never disagree with the parts.
    for (const state of ['open', 'closed', 'by_decision', 'mockup_stale']) {
      const summed = Object.values(reg.surfaces).reduce((a, s) => a + s[state], 0);
      assert.equal(reg[state], summed, `top-level ${state} must equal the sum over surfaces`);
    }
  } finally {
    rmSync(out, { recursive: true, force: true });
  }
});

test('round 7: the slots block is recorded as beyond the design, and cannot be quietly closed', () => {
  const out = mkdtempSync(join(tmpdir(), 'divergences-slots-'));
  try {
    const r = runEmitter(EMITTER, out);
    assert.equal(r.status, 0, r.stderr);
    const reg = JSON.parse(readFileSync(join(out, 'divergences.json'), 'utf8'));
    const item = reg.items.find((i) => i.id === 'crew-slots-block-beyond-design');
    assert.ok(item, 'the CREW SLOTS comparison must be in the register');
    assert.equal(item.surface, 'drill-in-and-dock', 'the cascade lives on the drill surface');
    assert.equal(item.state, 'by_decision', 'production exceeding the design is the operator\'s call, not a gap to close');
    // A superset item is not a fidelity gap, so it must not drag the drill surface\'s
    // fidelity verdict — that number has to keep meaning "does what is built match?".
    assert.equal(reg.surfaces['drill-in-and-dock'].open_superset, 0, 'a by_decision item is not counted open');
  } finally {
    rmSync(out, { recursive: true, force: true });
  }
});

test('a superset item declared CLOSED is refused', () =>
  withMutation(setState('crew-slots-block-beyond-design', 'closed'), (r) => {
    assert.equal(r.status, 1, 'marking "live exceeds the design" as closed must refuse');
    assert.match(r.stderr, /superset item cannot be "closed"/, r.stderr);
  }));

test('an item declared CLOSED that the tree does not show is refused', () =>
  withMutation(setState('traffic-log-kind-emphasis', 'closed'), (r) => {
    assert.equal(r.status, 1, 'an optimistic close must not shrink `open`');
    assert.match(r.stderr, /declared CLOSED but the tree does not show it/, r.stderr);
  }));

test('an item declared OPEN that the tree already shows is refused', () =>
  withMutation(setState('crew-slots-block-beyond-design', 'open'), (r) => {
    assert.equal(r.status, 1, 'a stale open must not inflate `open` either');
    assert.match(r.stderr, /declared OPEN but the tree already shows it closed/, r.stderr);
  }));

test('an unknown kind is refused rather than bucketed as fidelity', () =>
  withMutation(
    (src) => {
      const i = src.indexOf("id: 'traffic-log-kind-emphasis'");
      const j = src.indexOf("kind: '", i);
      const k = src.indexOf("'", j + 7);
      return src.slice(0, j) + "kind: 'not-a-kind'" + src.slice(k + 1);
    },
    (r) => {
      assert.equal(r.status, 1, 'a kind with no bucket would be miscounted silently');
      assert.match(r.stderr, /unknown kind "not-a-kind"/, r.stderr);
    },
  ));

test('the design-mockup read is non-vacuous: an unreadable cascade fails the slots predicate', () =>
  withMutation((src) => src.replace("'flag-bridge-console-lcars-mockup.html'", "'README.md'"), (r) => {
    // The predicate asks "does the DESIGN specify a slots block?". Pointed at a file with no
    // cascade it must FAIL — a scan that matches nothing must never read as "no slots found,
    // therefore the claim holds". This is the arm that keeps the round-7 finding honest.
    assert.equal(r.status, 1, 'a predicate whose input dried up must fail loudly');
    assert.match(r.stderr, /crew-slots-block-beyond-design/, r.stderr);
  }));

test('--provenance-only writes a commit sidecar and no register', () => {
  const out = mkdtempSync(join(tmpdir(), 'divergences-prov-'));
  try {
    mkdirSync(out, { recursive: true });
    writeFileSync(join(out, 'live-1440-x.png'), Buffer.from([0x89, 0x50, 0x4e, 0x47]));
    const r = spawnSync(process.execPath, [EMITTER, '--provenance-only', '--out', out], { encoding: 'utf8' });
    assert.equal(r.status, 0, r.stderr);
    assert.ok(existsSync(join(out, 'render.json')), 'I3 needs a commit beside the images');
    assert.ok(!existsSync(join(out, 'divergences.json')), 'a capability render makes no parity claim, so it must not write one');
    const prov = JSON.parse(readFileSync(join(out, 'render.json'), 'utf8'));
    assert.match(prov.commit, /^[0-9a-f]{7,40}$/, 'the sidecar must record a real commit');
  } finally {
    rmSync(out, { recursive: true, force: true });
  }
});
