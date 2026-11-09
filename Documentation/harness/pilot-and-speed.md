# Pilot mode and the speed changes: adopting them on another NOSTROMO instance

On 2026-11-06 the operator made the samplecluster fleet about 3x cheaper per merged PR and more than twice as fast. Before:
24-25M weighted tokens per PR, 3.2 merges an hour, 62 % of PRs contract-only, 9.6 review-gate runs per PR. In the
first three pilot hours: 7.7M per PR, 7.3 merges an hour, 18 % contract-only, one combined review per PR.

The operator then ordered the same changes for every NOSTROMO instance, the sampleproject one included ([private quotation omitted]). This page is the step-by-step. Part 1 arrives with the harness by
itself. Part 2 is a MASTER_PLAN edit for the XO, and Part 3 is work for the project's own lanes in their own repo.
The reasoning and the measurements are in the observer's plan of record (the samplecluster MASTER_PLAN §1 pilot block,
and the operator's decisions 7, 7b, 7c and 7d).

How an instance learns of it: the order is the news entry `Documentation/harness/news/2026-11-06-pilot-and-speed.md`.
After the pull and restart below, the term types `/harness-news` into the XO, which applies Parts 2 and 3 and
records the entry as applied on that instance. The tick prelude repeats a one-line reminder until it is done.

## Part 1: in the harness (git pull, then restart)

On the instance's host, in its clone of this repo:

1. `git pull --ff-only`, then `./startup.sh --restart`. The restart rebuilds and relaunches the broker, the term
   and the bridge in release mode. Running windows keep the code they launched with, so the restart is required.
2. Check `.env` for overrides of the new defaults. Delete `OBSERVER_TERM_EFFORT` and
   `OBSERVER_TERM_COMPACT_WINDOW` lines unless you mean to keep a different value.

What that brings:

- **Effort `high`** is the default launch level for the XO and every lane (it was `xhigh`;
  `term/lib/src/effort.dart`). Turns are faster and cheaper. A live `/effort` change in the XO still reaches every
  lane through the effort relay.
- **Compaction at 500K** is the default for every pane (it was 300K; `term/lib/src/cost_levers.dart`).
- **`PROCESS: pilot` support (#1000):**
  - `bin/nostromo-plan-state.py` reports `process=pilot`;
  - the dev-gate reminder on every dispatch prints the pilot rule instead of the four G-DEV gates;
  - the floor skips claim-vs-rerun, close-without-fix and escalation-aging;
  - `/tick` and `/super-tick` stop chasing gate lines, approvals and evidence labels;
  - `/new-master-plan` offers a pilot template.

  None of this changes anything until the plan carries the line (Part 2).
- **Headless Ctrl-C no longer kills a lane (#1000).** It sends Claude's stream-json interrupt, the lane keeps its
  session, and stopped panes are retired at once instead of lingering for 5 minutes.
- The earlier token levers (#997): the lane-state hook, the `chore` agent, sliced waits and review packs.

## Part 2: the XO's MASTER_PLAN edit

1. Add the line `PROCESS: pilot` next to `PLAN_STATE: IN_FLIGHT`.
   - It needs no harness window: MASTER_PLAN is the XO's file.
   - Confirm: `python3 bin/nostromo-plan-state.py` prints `process=pilot`.
2. Put the pilot rules in §1, replacing the G-DEV 7-step text. Use the operator's wording, adapted to the project:
   - one combined reviewer per PR (correctness, security and fit to the brief), in one pass;
   - only a HIGH finding is fixed before merge, with no re-review; MED and LOW findings go as one line in the PR
     body;
   - a green build and tests merge the PR;
   - a passing test is enough, with no red reproduction first and no full-surface run;
   - deny and allow tests only for authentication, authorisation, tenancy and keys;
   - the smallest option that delivers wins;
   - the XO rules in one line and adds no conditions, and mints no decision or version numbers for routine
     rulings;
   - plans only for multi-day work;
   - small PRs, with stacks no deeper than one.
3. **Integrate first.** Order the work so that the first goal is the thinnest end-to-end path a user can call.
   After that, every PR must extend something callable, and progress is reported as what a user can do plus plan
   steps closed, never as a PR count.
4. **Open design questions:** take their recorded defaults in one logged batch instead of deciding them one at a
   time.
5. **The safety rules stay unchanged:**
   - secrets: never printed, and the secrets scan stays;
   - no sudo outside an announced lab VM, and the shared-tree git rules;
   - builds off the fleet box;
   - operator approval for paid, irreversible or shared-infra actions;
   - only the XO acts as XO.

   **sampleproject:** its zero-leak directive is a data-exposure control, so its deny-and-allow tests stay on every
   path that can expose a file, name or field. That falls under "authorisation and tenancy" above.
6. Re-brief every lane with the rules, and drain the open PRs: merge each when green, and drop the HELD markers,
   owed lists and PLAN-CHECK lines.

## Part 3: the project's own repo (one lane, one small PR each, one review)

These live in the project repo, so each instance's lanes do them. The samplecluster PRs are worked examples to copy from.
They are in `review-maintainer/samplecluster`, read with `gh pr view <n> -R review-maintainer/samplecluster`.

| Change | What it does | samplecluster example |
|---|---|---|
| Merge rule | The merge train (or merge script) merges on a green build, tests, the secrets scan and no operator hold. It drops owner approvals, re-approval after a rebase and the four G-DEV verdict lines. If the train is held on its own old checks, merge this one PR by hand on green. | #727 (`REVIEW_GATES = False`) |
| One review command | One combined single-pass reviewer replaces `/check-your-plan`, `/check-your-work`, `/check-gaps` and `/check-security` in the lanes' workflow. | #741 (`/pilot-review`) |
| Skill gate | Only if the repo has an edit-time skill gate: gate only the few skills for formats on disk or on the wire. | #741 |
| Docs follow code | Contract or design documents are updated by one daily docs PR, not inside every code PR. | #750, #751 |
| Test what changed | The train tests the changed crates or packages plus their reverse dependencies. A full run every ~6 h, started by the train when idle, is the backstop. Suites run only for their directories. | #746 |
| Parallel tests | `cargo nextest` (or the project's parallel runner): one process per test across the builder's cores. Tests that are not parallel-safe go in a serial group and are never deleted. | §7d, samplecluster4 |
| Slow tests | Cut sleeps, timeouts and retries in the slowest tests to test-sized values. Make them faster, never weaker. | §7d, samplecluster4 |
| Overlapping runs | The next batch builds on top of the running one, at most 2 at once. If the lower run goes red, the upper one is discarded. | §7d, samplecluster4 |
| Fast path and priority | Docs-only and tooling-only PRs skip the full build, and a critical-path label heads the next run. | #733, #746 |

**sampleproject specifics:**
- Its train is the `BuildTrain` skill and its runner on the nodee build VMs. Those VMs are one pool shared with
  another harness, so overlapping runs must stay inside sampleproject's own share of the pool; ask the operator
  before taking more.
- The `RustCompile` skill's 2-core cap applies to local builds on a shared box, not to the build VMs.
- Its four gate commands live in its own `.claude/commands/`. The combined review replaces them in the lanes'
  workflow; the files can stay.

## How to tell it is working

Measure from the transcripts: `python3 bin/nostromo-token-kpi.py kpi` gives weighted tokens per merged PR per repo.
Also watch:
- **Merges:** merged PRs per hour, and the median time from opening to merge (`gh pr list --state merged`);
- **Reviews:** review subagents per merged PR, about 1;
- **Train run time:** the target is 5 minutes or less;
- **Outcomes:** what a user can do on main.

Expect the review and merge gains within an hour of the lanes being re-briefed. The test-speed gains arrive as
each Part 3 PR merges.
