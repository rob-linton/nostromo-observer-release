# Harness v3 — rollout and operation

## In plain English

The orchestrator spent a large share of its effort improving itself instead of driving the product.
Version 3 makes the checks advisory, freezes the harness while a plan is running, sends harness defects
to a backlog the operator reviews, and trims the loop instructions to about a third of their size. The
reasons are in [loop-rationale.md](loop-rationale.md).

## What changed

| Area | v2 | v3 |
|---|---|---|
| Floor | Three gates BLOCKED the operator surface; sequential; ~2 min | Advisory (`CLEAR`/`ATTENTION`), concurrent, slow gates cached ≤60 min (`--fast`); exits 0 |
| Harness edits during a plan | Any tick could edit and PR the harness | `bin/nostromo-freeze-guard.py` refuses them while `PLAN_STATE: IN_FLIGHT` |
| Harness defects | Became escalations that had to be closed by a PR | `bin/nostromo-harness-backlog.py`; landed by the operator with `/harness-review` |
| Green-claim corroboration | Only an XO re-run receipt | Also a green build train at the PR's head sha |
| Adversary panel | Fired from /tick and /super-tick; "no issues = failed audit"; all findings → escalations | /super-tick only; clean result allowed; delivery lenses by default (`mode: "harness"` for the harness); findings classed and routed |
| /tick housekeeping | ~10 tool calls | `bin/nostromo-tick-prelude.py` (one call) + `bin/nostromo-tick-snapshot.py` |
| Loop files | tick.md 104 KB, super-tick.md 79 KB | 18 KB and 12 KB; doctrine CLAUDE.md already states is not repeated, and rules for rare situations moved to [tick-reference.md](tick-reference.md) |
| CLAUDE.md promotions | Hourly, new bullets, crew dispatched to land them | Daily batch merged into existing bullets (net growth ≤ 0); a proposal file during a plan |
| Loop measurement | Model read 24 h of log by hand | `bin/nostromo-loop-stats.py`, including the harness/product commit split |
| Plan-fidelity fan-out | The XO authored the Workflow script inline every hour | Checked in as `.claude/workflows/plan-fidelity.mjs` (≤5 agents), called with args |

## Rolling it out on a ship

1. `git pull --ff-only` in the controller clone. The loop files are re-read on the next fire.
2. At a quiet moment, relaunch the XO session so it re-reads `CLAUDE.md` (read once at launch) and loads
   the freeze hook from `.claude/settings.json`. If the relaunch method also restarts crew panes
   (`./term/startup.sh --restart` does), follow CLAUDE.md's checkpoint-and-hold rule for the crew first.
   The hook is a project setting, so every ship that pulls gets it; worker clones are unaffected unless
   they hold their own `MASTER_PLAN.md`.
3. Check: `python3 bin/nostromo-plan-state.py` prints the plan state and whether the freeze is on;
   `python3 bin/nostromo-tick-prelude.py --diagnose` runs the prelude without its side effects (no disk
   reclaim, reaping, account sync or lane-report ack).

## Levers

| Need | How |
|---|---|
| Restore v2 blocking | `NOSTROMO_FLOOR_BLOCKING=1` in the controller's environment |
| Land harness changes during a plan | `/harness-review` (opens a time-boxed grant: `bin/nostromo-plan-state.py --grant --by operator …`) |
| Disable the freeze entirely | `NOSTROMO_FREEZE_GUARD=off` in the controller's environment |
| Slow-gate cache lifetime | `NOSTROMO_FLOOR_CACHE_TTL_MIN` (default 60; 0 disables) |

The freeze guard is a guardrail against the habitual paths (the Edit/Write tools, shell redirects,
`cp`/`mv`/`tee`/`sed -i`/`rm`, `git commit`/`push`/`rebase`, `gh pr create|merge`), not a sandbox: a
script that opens and writes a file itself is not seen. It fails open: a crash or unreadable plan allows the tool call and is logged to
`~/.observer-term/freeze-guard.log`. It freezes every file in this repo except `reports/`, `logs/`,
`ORCHESTRATOR_STATUS.md`, `MASTER_PLAN.md` and `.claude/settings.local.json`, and allows fast-forward
pulls and `git show origin/main:<file> > <file>` resyncs. Shell variables in a write target are expanded
from the environment and from assignments in the same command; a path it still cannot resolve is judged
by what follows the variable.

## Tests

Each new script has a selftest beside it (`bin/*-selftest.py`; `bin/nostromo-adversary-panel-selftest.js` and
`bin/nostromo-plan-fidelity-selftest.js` run the two workflows with mock agents at $0). The category and row-schema contracts that
`category-vocabulary` parses from tick.md are unchanged.
