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
| Green-claim corroboration | Only an XO re-run receipt | Also a green build train at the PR's head sha; for test / clippy / analyze claims a SHARED train step counts only when it exercised every code root the PR changed (the shared `haos-mcp` suite does not vouch for another crate) |
| Adversary panel | Fired from /tick and /super-tick; "no issues = failed audit"; all findings → escalations | /super-tick only; clean result allowed; delivery lenses by default (`mode: "harness"` for the harness); findings classed and routed; a failed lens, verifier or critic is reported and the run is never "clean"; an unanswered finding is UNVERIFIED (filed marked so), never refuted |
| /tick housekeeping | ~10 tool calls | `bin/nostromo-tick-prelude.py` (one call) + `bin/nostromo-tick-snapshot.py` |
| Loop files | tick.md 104 KB, super-tick.md 79 KB | 18 KB and 12 KB; doctrine CLAUDE.md already states is not repeated, and rules for rare situations moved to [tick-reference.md](tick-reference.md) |
| CLAUDE.md promotions | Hourly, new bullets, crew dispatched to land them | Daily batch to the skill or path rule that owns each learning (since PR-A, 2026-09-30); a proposal file during a plan |
| Loop measurement | Model read 24 h of log by hand | `bin/nostromo-loop-stats.py`, including the harness/product commit split |
| Plan-fidelity fan-out | The XO authored the Workflow script inline every hour | Checked in as `.claude/workflows/plan-fidelity.mjs` (≤5 agents), called with args |

## Rolling it out on a ship

1. `git pull --ff-only` in the controller clone. The loop files are re-read on the next fire.
2. At a quiet moment, relaunch the XO session so it re-reads `CLAUDE.md` (read once at launch) and loads
   the freeze hook from `.claude/settings.json`. If the relaunch method also restarts crew panes
   (`./term/startup.sh --restart` does), follow the checkpoint-and-hold rule (`pane-ops` skill, Crash.md) for the crew first.
   The hook is a project setting, so every ship that pulls gets it; worker clones are unaffected unless
   they hold their own `MASTER_PLAN.md`.
3. Check: `python3 bin/nostromo-plan-state.py` prints the plan state and whether the freeze is on;
   `python3 bin/nostromo-tick-prelude.py --diagnose` runs the prelude without its side effects (no disk
   reclaim, reaping, account sync or lane-report ack).

## Levers

| Need | How |
|---|---|
| Restore v2 blocking | `NOSTROMO_FLOOR_BLOCKING=1` in the controller's environment |
| Land harness changes during a plan | `/harness-review`; the OPERATOR opens the time-boxed window from their own terminal (`bin/nostromo-plan-state.py --grant --by operator …`). The guard refuses a grant from the Bash tool and plan-state refuses one where `CLAUDECODE` is set, so the model cannot open its own window |
| Disable the freeze entirely | `NOSTROMO_FREEZE_GUARD=off` in the controller's environment (a settings edit that sets it is refused while frozen) |
| Slow-gate cache lifetime | `NOSTROMO_FLOOR_CACHE_TTL_MIN` (default 60; 0 disables) |

**What the freeze guard covers.** "The repo" is this clone, any git worktree of it, and any other clone
whose origin is the same GitHub repository. While frozen it refuses:

- the Edit/Write tools on any file there except `reports/`, `logs/`, `ORCHESTRATOR_STATUS.md*`,
  `MASTER_PLAN.md*` and `.claude/settings.local.json` (the last only while the new content does not touch
  hooks);
- the freeze's own state (`.harness-unfreeze`, `harness-freeze.jsonl`, `.plan-state-last`) and any
  Claude settings file whose change mentions hooks, `disableAllHooks` or `NOSTROMO_FREEZE_GUARD`;
- git verbs that commit, push or rewrite the tree there (commit, push, cherry-pick, revert, am, rebase,
  tag, apply, switch, rm, mv, reset, clean), a merge or pull that is not `--ff-only` from origin/main, a
  checkout or restore from anything but HEAD / origin/main, a `git push` naming this repo's URL from
  elsewhere, and `gh pr …` / `gh api` writes on it;
- shell writes onto a harness file: redirections (`>`, `>>`, `>|`, `&>`, `&>>`, `<>`), `tee`, `cp` (incl.
  `-t` and a directory target), `mv` (both ends), `install`, `ln`, `rsync`, `dd of=`, `rm`, `truncate`,
  `touch`, `chmod`/`chown`, `sed -i` / `perl -i` in all their spellings, `patch`, `find -delete` / `-exec`,
  and `xargs` feeding a writer, including inside `bash -c` / `sh -c` / `eval` / `flock` and `$(…)`; leading
  `NAME=value` assignments and wrappers (`env`, `timeout`, `nice`, …) are looked through;
- `nostromo-plan-state.py --grant` from the Bash tool.

It allows keeping the clone current (`git fetch`, `pull --ff-only [origin main]`, `merge --ff-only
[origin/main]`, `stash`, `git checkout [HEAD|origin/main] -- <file>`, `git restore`, and
`git show origin/main:<file> > <file>` resyncs). Shell variables in a target are expanded from the
environment and from assignments in the same command, including `${VAR:-default}`; `$(git rev-parse
--show-toplevel)` resolves to the repo top; a path it still cannot resolve is judged by what follows the
variable. Heredoc bodies are data and are never parsed as commands.

**Limits.** It is a guardrail against the habitual paths, not a sandbox: code run by an interpreter (a
python heredoc, `python3 -c`, a script file) is not inspected, and a model set on getting round it can.
It fails open: a crash or unreadable plan allows the tool call and is logged to
`~/.observer-term/freeze-guard.log` (the selftest asserts no allow arm passed that way). Whether Claude Code
runs PreToolUse hooks on `!`-prefixed commands is unverified, which is why the grant must come from the
operator's own terminal. Every PLAN_STATE change any reader observes is appended to `harness-freeze.jsonl`
(`plan_state_change`, with `lifts_freeze` when it left IN_FLIGHT), so a plan flipped to lift the freeze
leaves a record whichever tool made the edit.

## Tests

Each new script has a selftest beside it (`bin/*-selftest.py`; `bin/nostromo-adversary-panel-selftest.js` and
`bin/nostromo-plan-fidelity-selftest.js` run the two workflows with mock agents at $0). The category and row-schema contracts that
`category-vocabulary` parses from tick.md are unchanged.

Review round 2 (2026-09-28) added arms for each fix and proved the load-bearing ones RED by mutation on a
full tracked-tree copy with an unmutated control: the train scope check (three scope arms fail when every
shared step is treated as covering every root), and the bounded post-kill drain (a `setsid` grandchild
holding the pipes hangs the prelude for 90 s without it).
