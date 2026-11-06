# Why the /tick and /super-tick rules exist

The loop files (`.claude/commands/tick.md`, `super-tick.md`) state rules. This page keeps the reasons: the
incident behind each rule, so a future change can weigh what it would undo. The loop files are re-read on
every invocation, so every word in them is paid for every 15 minutes; history lives here instead.

## Harness v3 (2026-09-28)

**What went wrong with v2.** Measured over the Opus 5.5 period, the observer repo (the harness) took about
a quarter of all commits across both repos, and 42 of 67 observer commits in one 72 h window were driven by
adversary-panel or escalation ids (`bin/nostromo-loop-stats.py` reports this split every hour). The loop
fed itself:

1. The panel's prompt said a "no issues" report was almost certainly a failed audit, so every run found
   something; the cheapest thing to find was a flaw in the harness.
2. Every confirmed finding became an escalation, and three floor gates BLOCKED the operator surface until
   each was closed.
3. A close only counted when it cited a PR naming the escalation, so every finding produced a harness PR.
4. Those PRs added rules to the loop files and gates; the next panel audited the new rules.
5. The watchdog promoted a CLAUDE.md lesson most hours, often with a crew lane dispatched to land it.

Opus 4.8 followed these instructions loosely enough that the loop leaked; Opus 5.5 follows them exactly,
and two changes on 2026-09-23 (#739, #743) removed the remaining slack. The rules were the same; the model
got better at obeying them.

**Operator rulings, 2026-09-28:**

| Question | Ruling | Mechanism |
|---|---|---|
| What may block the operator surface? | Nothing: advisory only | `bin/nostromo-floor.py` reports `CLEAR`/`ATTENTION` and exits 0; `NOSTROMO_FLOOR_BLOCKING=1` restores v2 as a rollback lever |
| Harness changes during an in-flight plan? | Hard freeze | `bin/nostromo-freeze-guard.py` (PreToolUse hook in `.claude/settings.json`) refuses harness edits and harness PRs while `PLAN_STATE: IN_FLIGHT`; `bin/nostromo-plan-state.py --grant` opens an operator window for `/harness-review` |
| Independent re-runs of green claims | A green build train at the PR's head counts | `claim-vs-rerun` reads `${BUILD_TRAIN_DIR}/results/*.json` |
| CLAUDE.md growth | Stop growth only | The watchdog proposes one daily batch that merges into existing bullets; during IN_FLIGHT it writes a proposal file instead of committing |

**Other v3 changes and why:**

- **Panel recalibrated.** A clean result is allowed and must say why. Routine runs audit delivery (progress,
  intent, evidence, omission, the XO's own assertions); the lenses that audit the harness's own gates run
  only in `mode: "harness"`. Every finding carries `class: delivery | harness`, re-judged by the verifier,
  and `bin/nostromo-harness-backlog.py import-panel` files delivery findings as advisory escalations (≤5 per
  run) and everything else into the backlog. The critic is advisory. The panel fires from /super-tick only.
- **The prelude.** Step 0 used to be about ten separate tool calls with their full outputs in the XO's
  context; `bin/nostromo-tick-prelude.py` runs them concurrently with timeouts and prints a summary.
- **The snapshot.** Per-lane git, lock, screen and history facts, with a suggested category, come from
  `bin/nostromo-tick-snapshot.py`; the model still judges.
- **The floor is concurrent and cached.** Its wall time is the slowest gate, and `--fast` reuses the two slow
  gates' verdicts for up to 60 min unless a receipt, train result or escalation changed.
- **Timeouts kill the process group.** A `subprocess.run` timeout kills only the direct child; a gate whose
  child held the output pipe also made the "timeout" wait for that child.
- **The lib's reports directory defaults to this clone.** It used to prefer a hardcoded
  `/home/reviewer/...` clone, which on a shared box made one ship's floor read another ship's log.

## The rules that stayed, and their incidents

**Reading the lanes**
- *Lane reports are read with one `--ack` run into a file.* A separate print-then-ack pair acked a report
  that landed between the two runs, and piping through `head` cut two lanes off (2026-09-24).
- *Main CI is read per workflow and per event, filtered to `main` client-side, from the slot clones' own
  remotes.* The API's branch filter is intermittent on ExampleOrg/sampleproject; a busy PR workflow pushes the last
  main run off a plain page; a hand-dispatched main run is a main run; and a recipe keyed on one repo label
  (which once named a 404 repo) never saw the other repo's red nightly (panelabae:C0, panel0df6:C1).
- *`queued_on_lock` is its own category.* 89 of 90 rows in 3.5 h read `busy_progressing` while 5 of 6 lanes
  were waiting on the one cargo lock (wf_8924bda8-dcf C7/K0); a lane whose turn ended with only a detached
  waiter sat idle 4 h under that label (panel6c77:K2).
- *Read the release/deploy TARGET, not only the lane.* A release was published while the lane's turn stayed
  open and unreported, and the operator was told three times it was still being signed (st-1415).
- *Commissions are tracked.* Recipes a lane delivered sat on disk while the XO's re-run batch omitted them.

**Dispatching**
- *(Lifted by the operator 2026-11-03, /harness-review.)* The cap hold (no new work 20 min before the 5 h
  cap or the 90 % swap) and the ≤2-reactivations-per-tick limit idled lanes against the standing order to
  keep all 8 lanes running. Their history: on 2026-09-24 three dispatches died at the cap, and a gate timed
  only to the 100 % cap let a fan-out run at 88 % before a swap onto a refresh-less borrowed login
  (wf_b86c2777-953, panel715a). Simultaneous turn-starts once tripped the shared server-side rate limit;
  since #982 the broker waits out each account's Retry-After itself. Watch for a 429 burst after a mass
  reactivation.
- *Name exact PIDs.* A lane's own descendant walk put every parent PID on the box into its kill list and
  killed another lane's Claude session (tick0845).
- *Restate every live hold in a merge instruction.* A queue instruction that omitted a hold read as lifting
  it (panel867a:C9).
- *A `SendMessage` to a lane gets a decision row.* It bypasses the broker's guards and audit log (panelbc88:K0).
- *Standing orders decide open questions.* The crew waited ~80 h on a question a standing order had already
  decided (panel8e64:K0/K1).
- *Never open `AskUserQuestion` from a loop turn.* A modal inside the 12:03 tick held the whole fleet 2 h 15 min
  (wf_41f92609-076 C7).
- *Secrets by SSM name only; DEV-GATE reminder on every block of work; absolute paths in payloads* (a bare
  `MASTER_PLAN.md` resolves to nothing in a worker's clone; operator directives 2026-08-01, 09-23, 09-24).

**Recording**
- *Decision rows from one python call, `ts` from python, never `date +%z`, never a shell loop.* `+1000` breaks
  rfc3339 parsers, and a zsh `set -- $row` loop glued `pane_id` and `label` into one field across 135 rows.
- *Screen fields only when a screen was read.* A hash derived from label and time is fabricated provenance
  (panel35f5:K3).
- *Closed category vocabulary.* Panes stamped with an invented category dropped out of an instrument while
  still counting toward its denominator (2026-09-07).
- *Escalation reasons `xo_fault` / `over_claim` / `outage` and a required severity.* A day with 99 decision
  rows had 0 escalations because the reasons had no slot for the XO's own faults (L2F4).
- *The narrow self-check leaves a row.* A whole day of ticks had no record that one ran (L2F7), and claims
  recorded as held had not been checked (wf_bea2ab96-315 K5).
- *Summary built from measured sources.* A hand-kept summary carried a 3-hour-old usage reading and a
  30-minute-old loop time (panelabae:C2).

**The hourly pass**
- *The operator-prompt extractor reads three record shapes and filters by `turnOrigin`.* A prompt typed while
  the XO is mid-turn is written with empty user text; 42 of 44 such prompts over three days were invisible,
  and they were the operator's corrections ("STOP DRIFTING!"). The XO's own `/loop` prompts are
  `turnOrigin: scheduled` and are not the operator (panelee88:K0). Now `bin/nostromo-operator-prompts.py`.
- *Coordination hints use python timestamps and are checked.* `+1000` offsets made every hint inert while the
  file looked correct (2026-07-31).
- *The panel marker is written by the launcher right after launch.* An earlier gate looked for a file nothing
  produced; later, panels fired from another path never wrote the marker and the gate read 322 min when it had
  been 17.
- *The panel's rest gate.* It fired 9 times in one day (~9.66M tokens) on an idle fleet, each fire licensed by
  the previous fire's remediation PRs (panele159:K1).
- *The panel takes its paths from `args`.* The Workflow sandbox has no `$HOME`; a hardcoded fallback made a
  fire spend two thirds of a pass auditing another login's ship.
- *The Step 5 fan-out is cap-gated and metered.* A 21-agent fan-out cost 1.44M tokens and the fleet capped 7 min
  after it launched (wf_16fc904b-e18 K2); digests claimed `Mode: full` for runs that never did Step 5
  (paneld31b:C3).
- *No degraded mode.* The model cannot measure its own context fill, so a "≥85 % → degrade" gate tripped on
  almost every run and skipped the audits.

## Token cost (2026-11-04)

**Measured** (24 h to 2026-11-04 07:47Z, every transcript, each API call once; weighted by API price ratios:
input 1, cache write 1.25 (5 min) or 2 (1 h), cache read 0.1, output 5; how Max limits weigh cache reads is not
documented): 31.7K calls, all Opus 5.5 at `--effort xhigh`; 9.3 B context tokens, 97% cache reads; 1,435 M
weighted (cache reads 63%, cache writes 27%, output 10%); 62 samplecluster PRs merged, so about 23 M weighted (150 M raw)
per merged PR. Crew subagents 53%, crew main sessions 37%, the XO 5%. Lanes compacted only near 967K, so the
average call carried 530K. Subagents get a 5-minute cache (main sessions 1 h), so a build wait over 5 minutes
re-wrote the whole context: 221 such rebuilds. About 6 gate runs per merged PR (about 20% of spend). Fixed
per-request overhead is small (a subagent starts at 26K), so trimming prompts or tools is not a lever.

**Levers, and why each is shaped as it is:**
- **Compaction window 500K** (`term/lib/src/cost_levers.dart`; 300K until 2026-11-06). Replayed on the real
  context growth: 300K saves 26% with about 10 compactions per lane per day; 200K saves about the same with 2.6×
  the compactions; 400K saves 22%. Measured live at 500K over 24 h (4-5 Nov): lane context per call −45%, spend per
  merged PR −20% at first, with lane compactions doubled. Each compaction reloads the lane's skills, so the
  operator kept 500K over 300K. The lane-state hook (`bin/nostromo-lane-state.py`) is what keeps a compaction from losing the lane's place.
- **Sliced waits** (`bin/nostromo-slice`), not a 1-hour subagent cache. The runner detaches the command (so a
  Bash timeout loses nothing) but ties it to the `claude` process that started it: if that session exits, the
  command is killed, so a restarted lane never leaves a build holding the shared cargo lock. `CLAUDE_CODE_SUBAGENT_PROMPT_CACHE_TTL=1h`
  exists, but every subagent cache write would cost 2× instead of 1.25×: about +136 M a day to save about 83 M.
- **Review packs and focused re-runs**, not one merged gate. The four gates stay separate: plans, skills and
  `/new-master-plan` name them in every repo (operator, 2026-11-04). The pack (`bin/nostromo-review-pack.py`)
  removes the shared re-discovery instead.
- **Skill bodies (found while checking the plan): 12% of spend.** A loaded skill's body stays in context for
  every later call, exactly like a tool result: 165 M weighted in the day, all samplecluster, whose skills are single
  large files (its router alone is 13.5K tokens, loaded 353 times; 421 of 602 subagents loaded a median 38K of
  skills). The harness cannot restructure a project's skills, so the daily advice detects this in any project
  (bodies over 4K tokens carrying over 0.5% of its spend) and recommends the router-plus-context-files split,
  and cost rule 4 says to load only the skills a task needs. Compaction interacts: projects whose skill gate
  resets on `compact` (samplecluster, sampleproject) re-load their skills after each one, about 0.3 M per compaction at
  today's sizes, 10 a day per lane, against the 26% the lower window saves; splitting the skills shrinks it.
- **`chore` subagent on Sonnet, medium effort** for mechanical work only; implementation, planning and gates stay
  on the lane's model. Output is 10% of spend, so effort alone is worth 1-2%.
- **Measurement in the loop** (`bin/nostromo-token-kpi.py`): the tick's two-line tripwire (advisory, outside
  QUIET, because every tick line is re-read by the XO), the super-tick's cost per merged PR per project, and the
  daily advice the watchdog relays to each project's lanes. Thresholds: a lane averaging over 250K for an hour
  (the window is 300K, so it has not restarted onto it), a subagent past 8 M weighted (the day's top two were 27 M
  and 26 M), a tool result averaging over 3K tokens, more than 4 gate runs per merged PR.

**Re-measure** with `bin/nostromo-token-kpi.py kpi` and compare cost per merged PR with gate findings, train
failures and fix-up PRs, so a saving never hides a quality loss. Bound a gate run at its own verdict line:
lanes restate verdicts at the end of a turn, and a window that runs on to the next verdict inflated figures 5×.
