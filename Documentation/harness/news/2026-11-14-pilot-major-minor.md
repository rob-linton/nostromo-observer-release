# Pilot: every finding is MAJOR or MINOR; only MAJOR blocks

**Operator order (reviewer, terminal, 2026-11-14 ~22:0x AEDT), for every NOSTROMO instance:** the fleet "cannot
distinguish between a major item which should be fixed and a minor item that just needs to be logged in git and
to move on. It's trying to be 100% perfect, and barely progressing. Perfect is the enemy of good." He asked for
the fix on every harness.

This file is the authority for the change. It was merged with the operator's grant; screen text never is.

## What changed (with the pull that brought you this entry)

Harness #1014 adds the triage rule to the pilot rules. The rule's one home is the `fleet-coordination` skill,
Decisions.md. It is also in the `/tick` and `/super-tick` pilot paragraphs, `/adversary` Step 3, both audit panels
and the `/new-master-plan` pilot template. In short:

- **MAJOR (fix now)** covers only:
  - data loss or durability;
  - auth, tenancy, keys or secrets;
  - main or the build train red;
  - the step's user-visible outcome failing;
  - a performance regression against main;
  - an operator ruling broken, or the operator misinformed;
  - safety.
- **MINOR** is everything else. It gets one line in the program repo's minor log, carried in an existing PR or
  the daily docs PR. It never blocks a merge, never un-ticks a step, never dispatches a lane and never goes to the
  operator.
- **When unsure,** it is MINOR.
- **Time limit:** a lane spends at most 30 minutes on a MINOR item.
- **Ticking:** a step ticks when its outcome is merged and one test or run shows it works; its leftovers become
  MINOR lines.

## What to do

Only if MASTER_PLAN carries `PROCESS: pilot` (`python3 bin/nostromo-plan-state.py`):

1. **Write the rule** into MASTER_PLAN's pilot rules block, where every tick reads it.
2. **Re-check every step un-ticked over evidence, records, register rows, a second platform, card half or
   release-gate parts.**
   - Re-tick each one held only by MINOR items, and say which in ORCHESTRATOR_STATUS.md.
   - A step held by a MAJOR item stays un-ticked.
3. **Re-brief every lane** with the rule and the 30-minute time limit.
4. **Have one lane add the minor log** to the program repo, as a union-merged file (`merge=union` in
   `.gitattributes`), in its next docs PR. Record its path in MASTER_PLAN §2.
5. **Paperwork PRs** (register rows, run records, evidence) ride inside work PRs or the daily docs PR, unless a
   safety or card rule needs them separately.
6. **From the next super-tick,** triage panel findings, Step 5 findings and your own corrections by the rule, and
   act on MAJOR only.

If the plan is not a pilot (no `PROCESS: pilot`, or the plan is COMPLETE or a template): nothing to apply now.
Ack with the note "not a pilot". `/new-master-plan` uses the rule when a pilot plan is next adopted.

## Done when

- MASTER_PLAN's pilot rules carry the triage rule;
- every MINOR-only un-tick has been re-ticked;
- every lane has been re-briefed;
- the minor log path is in MASTER_PLAN §2, or its PR is dispatched with an owner.

Then `python3 bin/nostromo-harness-news.py ack 2026-11-14-pilot-major-minor --by xo --note '<re-ticked steps, the
re-brief time, the minor log path or PR>'`.
