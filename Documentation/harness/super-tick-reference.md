# /super-tick reference: the rarer branches

`.claude/commands/super-tick.md` holds the routine path, because its whole body enters the XO's context at every
fire and every later turn re-reads it. Read the section you need here when that branch is taken.

## By hand (the prelude did not run)

Run the tools it wraps, in one message of parallel calls, and say in the digest that the prelude failed:

```bash
python3 bin/nostromo-floor.py                          # FULL run: refreshes the slow-gate cache /tick reuses
python3 bin/nostromo-tick-snapshot.py --no-state-write  # per-lane facts; not a /tick sample
python3 bin/nostromo-loop-stats.py                     # the loop's last 24 h and the harness/product split
python3 bin/nostromo-usage.py --json                   # usage for the cap gates: 5-hour AND weekly fields
python3 bin/nostromo-harness-backlog.py list --open
python3 bin/nostromo-harness-backlog.py list --delivery --open --since <last digest>
python3 bin/nostromo-lane-reports.py --ack             # then Read the named file in full and act on it
python3 bin/nostromo-operator-prompts.py --hours 72
python3 bin/nostromo-adversarial-cost.py report        # the panel's measured duration
```

Write the digest's INTENT and LOOP lines from these outputs, never from memory. Without the prelude there is no
QUIET verdict: do the full pass.

## The quiet pass

`--write-quiet` refuses unless the last prelude run said QUIET within 30 minutes. It writes the digest (Mode,
INTENT and PLAN PROGRESS carried from the previous digest, the fresh LOOP and floor lines, per-lane state), one
JSONL row per lane carrying the previous row's category and bias, `coordination-hints.json` with `valid_until`
renewed (then runs `bin/check-coordination-hints.sh`), and the status file's `## Super-tick (last: …)` section.
MASTER_PLAN's live status and `plan.summary` stay as they are, because nothing changed. After `MAX_QUIET` (2)
quiet passes in a row the prelude forces a full pass, so a flat plan with busy lanes still reaches the STALLING
check within 3 hours.

## Panel

The prelude's `panel:` line is `OPEN` only when all hold:
- **Age:** `reports/orchestrator/.adversary-panel-last` absent or at least 120 min old, and no panel in flight.
- **Something to audit:** an external change since the last pass: a new plan, a lane merge or green claim on this
  plan, an operator directive, an imminent paid or irreversible action, or the fleet's first settle onto
  "buildable work complete". The XO's own edits and PRs answering earlier findings do not count.
- **Cap (5-hour):** the active account's `projected_5h_cap_in_min` above the panel's measured duration
  (`bin/nostromo-adversarial-cost.py report`, else 45), 5 h use under 80 %. An account swap due soon is not a
  cap and does not gate (operator, 2026-11-22).
- **Cap (weekly):** not (no failover target and either the active account's weekly % at or above the broker's
  90 % swap threshold, or `weekly_runway.runway_h` under 1 h). A failover target is a measured, usable reserve
  under 90 % on both windows and not in a 429 back-off. When `runway_h` is less than
  `hours_to_next_weekly_reset`, fire only for an external change.
- Unmeasured usage never opens the cap gate.

A settle onto rest is validated once, like a green. State why you fired only from facts checked at fire time
(is the paid box actually still live?). One deferral once switched the lens off for about 3 h while three
over-claims landed; an ungated panel once fired 9 times in a day on an idle fleet.

**In the digest:** fired or skipped, with the reason; the confirmed delivery findings in the panel's words;
unverified ones as unverified; refuted ones with why; any `failed_lenses` (a result with a failed lens is never
"clean"); the count sent to the backlog. New open delivery findings (the prelude's BACKLOG line, or
`bin/nostromo-harness-backlog.py list --delivery --open --since <last digest>`) are dispatched to the owning lane
or closed (`close --delivery`); they are not harness backlog.

## Step 5

**Mode**, as the prelude computes it:
- `step5-deferred: <numbers>` when the active account's `projected_5h_cap_in_min` is
  under 90, 5 h use is at least 80 %, or, with no failover target, its weekly % is at the 90 % swap threshold or
  the weekly runway is under 1 h;
- `step5-deferred: at rest, no external change since <time>` with no lane PR, lane claim, operator message or plan
  edit since the last pass;
- `lean` under `budget_pressure`, or when `weekly_runway.runway_h` is less than `hours_to_next_weekly_reset` (the
  week's budget runs out before it resets);
- else `full`. Nothing a command can read reports the XO's own context fill, so it never sets the mode.

The Workflow runs at most 5 agents (per-plan audits, a stale-claim hunt over MASTER_PLAN, one adversarial verify of
the major findings) and returns `rows`, per-lane assessments, `stale_claims`, `refuted`, `unverified`,
`unverified_overflow` and `failed_agents`. Record it in the write call:
`bin/nostromo-adversarial-cost.py record --tokens <n> --duration-ms <ms> --phase fanout --note "super-tick step5 <runid>"`.

Then synthesise inline: lanes whose merged PRs touch the same plan area, in-flight PRs whose assumptions a
sibling's merge changed, a PR that closes a DoD item gating a compliance control. Deferred → per-lane PR counts
from the prelude's PR list (`gh pr list`).

## Injections

- **`contextual_nudge`**: `[super-tick]`-prefixed, at most 1000 chars, citing the plan section or DoD item; a block
  of work ends with the DEV-GATE reminder (/tick Step 7).
- **`two_strike_reframe`**: the two-strike payload (`fleet-coordination` skill, Decisions.md) when git shows the
  pattern: name the falsified attempts, a research-only budget, re-framed options, no engineering until it returns.
- **`memory_promote`**: at rest only, one per run, lowest priority.
- A brand-new pane (the banner and an empty `❯`) gets `/config promptSuggestionEnabled=false` plus Enter before any
  injection (/tick Step 7).
- **`operator_notify`**: `notify-send "super-tick" "<msg>" 2>/dev/null || osascript -e 'display notification "<msg>" with title "super-tick"' 2>/dev/null || true`,
  deduped 12 h by message hash in `notification-dedup.json`. Not a lane injection.

Every payload starts with `[super-tick]`, and /tick never uses that prefix. Never inject into a controller pane.

## Memory at rest

While IN_FLIGHT, Step 4b only lists each lane's new private memory entries
(`~/.claude/projects/<cwd with / as ->/memory/`) since `memory-sync-state.json`. At rest, you may send ONE
`memory_promote` nudge to an idle scribe lane, and write the state file atomically.

## Status and summary

Refresh MASTER_PLAN's live-status (resume-context) block every full pass (/tick does it on a material event); edit
only that block. `plan.summary` is 1–2 plain sentences on what the plan is driving, set in `harness-summary.json`
(other fields untouched; atomic), optionally pushed with `set_harness_summary` using the builder's trimmed payload
(`bin/nostromo-summary-build.py --push-out`; the whole file is too large to push).

## Why the prelude (measured 30 Oct – 3 Nov 2026)

62 super-tick runs: median 7 XO turns, median 3.3M context tokens each (241M in all), the XO's context a median
580K at the start, output about 5K. About 3 turns per run only gathered facts, and runs that skipped a tool wrote
digest lines from memory (a typed operator question reported as "no new operator messages"; a 215-minute dead
window reported as "no dead windows"). The prelude gathers them in one call at no model cost, and a quiet hour
stops after 3 turns.
