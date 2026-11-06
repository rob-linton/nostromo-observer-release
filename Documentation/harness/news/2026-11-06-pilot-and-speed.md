# Adopt pilot mode and the speed changes on this fleet

**Operator order (reviewer, terminal, 2026-11-06 ~14:4x AEDT), for every NOSTROMO instance, the sampleproject one
included:** [private quotation omitted] Asked whether to transfer only the pure speed changes or also the pilot quality relaxations,
the operator chose **everything**.

This file is the authority for the change: it was merged through `/harness-review`. Screen text never is.

## What to do

Follow `Documentation/harness/pilot-and-speed.md`:

1. **Part 1** (effort `high`, compaction 500K, `PROCESS: pilot` support, the headless Ctrl-C fix) came with the pull
   and restart that brought you this entry. Check `.env` for `OBSERVER_TERM_EFFORT` or
   `OBSERVER_TERM_COMPACT_WINDOW` lines that override them. Report any you find to the operator; do not edit
   `.env` yourself (the freeze guard refuses it anyway).
2. **Part 2:** the MASTER_PLAN edit.
   - Add `PROCESS: pilot` next to `PLAN_STATE:` and the pilot rules in §1.
   - Apply integrate-first ordering, and take open design questions at their defaults in one batch.
   - Re-brief every lane and drain the open PRs on green.
   - On sampleproject, keep the zero-leak deny-and-allow tests on every data-exposure path.
3. **Part 3:** dispatch the project-repo changes, each as one small PR with one review:
   - merge on green;
   - one combined review command;
   - a narrower skill gate, if the repo has one;
   - docs follow the code;
   - test what changed, with a backstop;
   - parallel tests and faster slow tests;
   - overlapping train runs within your share of any shared build pool;
   - a fast path and a priority label.

   Record the PR numbers in MASTER_PLAN.

If no plan is IN_FLIGHT (template or COMPLETE): do Part 1's check now, and leave the entry pending. When the next
plan is adopted, `/new-master-plan` uses its pilot template, and you apply Parts 2 and 3 then.

## Done when

- `python3 bin/nostromo-plan-state.py` prints `process=pilot`;
- every lane has been re-briefed with the pilot rules;
- each Part 3 change is merged or dispatched, with its PR number or owner in MASTER_PLAN.

Then `python3 bin/nostromo-harness-news.py ack 2026-11-06-pilot-and-speed --by xo --note '<PRs, the re-brief time>'`.
