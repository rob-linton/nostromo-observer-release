# Plan: shrink CLAUDE.md into an index backed by skills

Status, 2026-10-01: all six decisions settled (section 8). P0 done; PR-A merged (#977); PR-B merged (#978),
reviewed row by row by five coverage reviewers and one accuracy reviewer; the global `~/.claude/CLAUDE.md`
trimmed (52,094 → 7,993 bytes). PR-C (P3–P5) built: CLAUDE.md is the index (178 lines, 12,801 characters),
parity passes, 31 references repointed, six descriptions trimmed, the adherence probes run. It merges once
PR-A has reached every ship's clone (P1 exit).
Companion files in this directory:

- `claude-md-inventory.tsv`: every one of the 642 blocks in today's CLAUDE.md, with its line, size and
  one destination each (legend in the appendix).
- `claude-md-proposed-index.md`: the proposed new CLAUDE.md, in full. PR-C made it CLAUDE.md and removed
  this copy (`git show source-revision-1162:Documentation/harness/claude-md-proposed-index.md`).

## 1. Summary

CLAUDE.md is 303,585 bytes: 1,050 lines, about 76K tokens. It loads into every session started in this
repo, including the XO and every general-purpose or Workflow agent the XO spawns. Most of it is doctrine
that matters only in particular situations, so it can load on demand instead.

The target has three layers:

1. **CLAUDE.md becomes a short index.** It keeps only the rules every session needs, compressed, plus a
   table saying which skill to load when. Draft: 171 lines, 11,962 characters, about 3K tokens (−96%).
2. **Six new knowledge skills plus a ported `skill-authoring` skill** hold the situational doctrine. Each
   has a short router `SKILL.md` and context files that are read only when needed. Existing skills
   (`/tick`, `/super-tick`, `/new-master-plan`, `/account-usage`, `/ssm-secrets` and others) take the
   parts they already own.
3. **Four path-scoped rules** (`.claude/rules/*.md`) hold facts about code in `backend/`+`app/`,
   `broker/`, `term/` and `flagbridge/`.

Two kinds of content do not go into new skills, on purpose. Facts about one area of the code go into
path rules, because Claude Code loads a path rule by itself whenever a matching file is read, while a
skill loads only when the model chooses it. Rarer `/tick` procedures go into
`Documentation/harness/tick-reference.md`, which `/tick` already uses as its on-demand annex. CLAUDE.md
cross-references both.

Every statement gets rewritten on the way: the rule first, one clause of why, no incident narrative, no
shouting, one home per fact. Nothing is thrown away. The inventory tracks every block, a parity check
proves every identifier still exists somewhere, and the pre-index file stays reachable by commit SHA.

The work lands as three PRs. **PR-A** stops the watchdog appending to CLAUDE.md. **PR-B** adds the new
homes without touching CLAUDE.md. **PR-C** rewrites CLAUDE.md, repoints every reference to it and trims
skill descriptions. Each XO picks up the new CLAUDE.md at its next natural restart. All six decisions are
settled (section 8).

## 2. Where we are (measured)

| Measure | Value |
|---|---|
| Size | 303,585 bytes = 301,447 characters, 1,050 lines, ~46K words, ~76K tokens |
| Growth | 46K (2026-05-16), 95K (06-30), 171K (09-06), 235K (09-17), 312K peak (09-28), 303.6K after Harness v3 |
| Growth engine | 130 of the 282 commits that touched it are watchdog "promote learnings from session memory" commits. Before the net-zero rule of 09-28, each one added 370–970 bytes. |
| Curated doctrine | 197K bytes, 65% of the file. "Verification integrity" alone is 78K. |
| Very long lines | 73 lines of 1,000+ characters hold 105K bytes. Merging text into an existing bullet shows up as "+1 −1" in git numstat, so counting lines hides the growth. |

(Correction to my previous message: the 303K figure is the size after Harness v3, not the peak. The
peak was 312K on 2026-09-28. The 301K figure is characters and 303.6K is bytes of the same file; the
working tree matches HEAD.)

**Who pays for it.** The XO at every launch. Every general-purpose and Workflow agent, because an agent
loads CLAUDE.md unless its definition sets `omitClaudeMd` (checked in the Claude Code 2.1.285 binary;
the built-in Explore agent sets it). Any crew lane working in this repo. Crew in other repos never read
this file, and neither does the Flag XO, whose home is `/home/reviewer/nostromo-flag`.

**Claude Code's own limits** (read from the 2.1.285 binary, not assumed):

- The size warning ("Large CLAUDE.md will impact performance") fires above max(40,000 characters, 5% of
  the model's context window × 3 or 4 characters per token): 40K on a 200K-context model, 150K–200K on a
  1M model. The file is over both.
- The skill listing gets about 1% of the context window × 4 characters: roughly 8,000 characters on a
  200K model and 40,000 on a 1M model, shared with user and plugin skills. Each description is capped at
  1,536 characters. Once the listing is over budget, the least-used skills are listed by name only,
  which silently hides them. Before PR-A this repo's commands used 12,103 characters of listing (52
  of its 53; one description did not parse).
- Files in `.claude/rules/` with `paths:` frontmatter load only when a matching file is read; files
  without it load every session.

**Precedent.** sampleproject6 did this on 2026-09-29 (PR #8775): CLAUDE.md went from 346,787 bytes to a
193-line, 13.3 KB index. Along the way, about 40 of its 140 doctrine bullets turned out stale or wrong
and were fixed rather than carried over. It built the tools this plan reuses:
`scripts/check-claude-instructions.py` (size and frontmatter report), `scripts/skillmove-parity.sh`
(identifier parity for moved text) and the `SkillAuthoring` skill (placement rules and style). The
watchdog already routes sampleproject promotions to skills and path rules (#975). The observer route is
the one still appending to CLAUDE.md.

## 3. Target design

### 3.1 Placement rule (every fact has one home)

| The fact is... | Home |
|---|---|
| Something that must happen whatever the model decides | A hook or `settings.json`, not prose |
| Needed in nearly every session here, and fits a line or two | `CLAUDE.md` |
| An invariant for one area of the code | `.claude/rules/<area>.md` with `paths:` globs |
| A procedure, a failure mode and its fix, or situational doctrine | The owning skill |
| Needed only while `/tick` runs, every tick | `.claude/commands/tick.md` |
| Needed only in a rarer tick situation (floor, escalations, receipts) | `Documentation/harness/tick-reference.md` |
| Why a rule exists, or an incident story | `Documentation/harness/loop-rationale.md`, or git history |
| A live-infrastructure fact (a host, IP, login or box-specific tool version) | The owning skill, dated, with the command that re-measures it |
| Specific to one program (HAOS, sampleproject) | That program repo's skills |

A CLAUDE.md line that summarises a rule points to the skill that holds the detail. The detail's one home
is the skill; the summary must not contradict it.

### 3.2 New skills

All live at `.claude/skills/<name>/SKILL.md`, use kebab-case names like this repo's commands, and have
a quoted description of 400 characters or fewer, written as "what it does, then Use when...". Each
`SKILL.md` is a router of about 150 lines or fewer: the purpose, a table of context files ("read it
when"), the few rules that apply every time it loads, and a closing "Keeping this skill current"
section. Raw bytes are what the inventory routes there today; targets assume the compression in
section 4.

| Skill | Loads when | Context files | Raw in | Target |
|---|---|---|---|---|
| `pane-ops` | Injecting into a pane in an unusual state; a pane is hung, parked, capped or throttled; respawning; crash recovery | `Driving.md` (tags, provenance ladder, buffered text, pickers, stale-screen tells, bus flush, model check, live prompt-suggestion toggle), `Recovery.md` (the directive-1 decision tree, stalls, wedge vs build-wait vs rate-limit, post-merge park, `/compact`, fatal-context recovery), `Caps.md` (5-hour, weekly and >24 h caps, throttles, `total_tokens` misreads, failover), `Headless.md` (stdin turns, background waits, `VERDICT` lines, cap-kill error state), `Crash.md` (snapshot before respawn, leftover mutations, `git cherry`, rebuilding from git and transcripts, journal reading, park = checkpoint and hold) | 34.7K | ~14K |
| `verification` | Relaying or accepting a done/green claim; writing or reviewing a check, gate, instrument or test; UX sign-off | `Claims.md` (evidence tiers, served-surface checks, pushed vs local, box-side evidence, literal requirements, re-run and binary provenance, docs: code is the only oracle), `WritingChecks.md` (vacuous premises, wrong subject, prove red and green, present-but-empty, three-valued health, vocabulary mismatch, grep anchoring, rollups from exit codes), `UX.md` (the directive-4 procedure, design direction, exact-condition renders, Flutter `integration_test`, red-text scans, DTD screenshots) | 60.8K | ~24K |
| `fleet-coordination` | Writing a lane's brief; a worker offers options or proposes spend; sequencing or merging PRs; handoffs between lanes; Workflow fan-out | `Decisions.md` (recommended picks, the comprehensive option, the testing cost hierarchy, the two-strike detection and 5-part nudge), `Merges.md` (plan sequencing gates, land green before stacking, build trains, trial merges, authorship), `Lanes.md` (what every brief must carry: never end a headless turn on a background wait, the cargo lock, session-unique DB and Redis URLs, no host-wide changes; relayed handoffs, no idle lanes, model-aware routing, the deploy lane), `Workflows.md` (fan-out caps, staggering, no startup burst, sandbox `process.env`) | 30.5K | ~12K |
| `shared-box` | Building, testing, freeing disk or memory, or killing processes on the shared Linux box; creating a lab VM | `Builds.md` (cargo lock, jobs cap, memory-gated holds, sccache wedges, shared-target provenance), `Disk.md` (tmpfs `/tmp`, target reclaim), `Processes.md` (killing by PID, process groups, journal, Linger), `TestIsolation.md` (per-user tmp roots, loopback sshd, `unshare` harness), `Lab.md` (Proxmox VMs on `vmbr1`, pointing to `Documentation/proxmox-vpn-vmnet-setup.md`) | 19.5K | ~8.5K |
| `shell-git` | A shell, git, gh or python command behaves unexpectedly or silently does nothing | `SKILL.md` symptom index, then `Shell.md` (zsh vs bash, bfs, grep engines, pipes, traps, signals), `Git.md` (index, stash, rebase, worktrees, squash), `GitHub.md` (close keywords, quota, merge polling), `Python.md` | 20.1K | ~9K |
| `nostromo-stack` | Starting, restarting or configuring the stack; effort, model, renderer, ports, bus, windows, Slack setup | `Startup.md`, `Effort.md` (launch flag, relays, headless), `Renderer.md` (`tui` default, prompt suggestions), `MultiInstance.md` (`setup.sh` ports), `Bus.md` (push bus, sidebar), `Windows.md` (sizing, layout presets, cross-platform). `SKILL.md` also carries a symptom index into the path rules (for example "the terminal renders everything bold and underlined" → `.claude/rules/term.md`, the xterm.dart SGR sanitiser). | 27.5K | ~13K |
| `skill-authoring` | Writing a skill, path rule or CLAUDE.md rule; promoting a learning | none (ported from sampleproject6 `SkillAuthoring`, with section 3.1's table) | n/a | ~6K |

### 3.3 Path rules

| File | `paths:` | Takes | Raw |
|---|---|---|---|
| `.claude/rules/observerd.md` | `backend/**`, `app/**`, `bin/capture-fixtures.sh` | observerd event flow, HTTP surface, storage, alerts, hook installer, v1 gotchas and non-goals | 5.7K |
| `.claude/rules/term.md` | `term/**` | xterm.dart SGR sanitiser, screen serialiser, ready detector, reconnect, native window sizing (keep Swift and GTK in sync), sidebar render-leak rule | 7.0K |
| `.claude/rules/broker.md` | `broker/**` | local UTC offset before tokio, fmt/clippy state, lock-free roster | 0.7K |
| `.claude/rules/flagbridge.md` | `flagbridge/**` | wire values frozen, manual deploy, secret regenerated when env is empty | 0.6K |

### 3.4 Existing homes that take content

| Home | Takes (inventory destination) | Note |
|---|---|---|
| `.claude/commands/tick.md` | `tick` (9.1K raw) | Slack policy lines, turning prompt suggestions off first on a brand-new pane (tick.md does not have this yet), `tick_bias_applied` vocabulary, `ask_operator` on a per-login ship, `set_harness_summary` truncation, MASTER_PLAN live block, sprint line. Much is already there. Tick.md loads on every tick, so keep its net growth under ~2K and send rare items to tick-reference. |
| `Documentation/harness/tick-reference.md` | `tick-reference` (15.9K raw) | New sections: git-push broadcast, per-tick snapshot and collisions, floor and escalations (I8, claim-vs-rerun receipts and `claim_ref`, append-only logs, `--match` closes, structured closes, stand-downs, unmerged-work blind spots, widening a gate), instrument runner convention, resyncing loop files |
| `/super-tick` | `skill:super-tick` (6.8K) | Bias hints, super-categories, artefacts, bus health, action-budget precedence, memory sync, no degraded mode, audit agents' cwd. Nearly all are present already; confirm each and add what isn't. |
| `/new-master-plan` | `skill:new-master-plan` (2.3K) | Handover re-points (`floor-config.json`, the panel's repo pointer); it has none of these today |
| `/nostromo-watchdog` | `skill:nostromo-watchdog` (1.7K) | Worktree and `--ff-only` rules for committing promotions |
| `/account-usage` | `skill:account-usage` (4.8K) | Account sharing; never copy `.credentials.json` for a second login (use `setup-token`). Partly present. |
| `/ssm-secrets` | `skill:ssm-secrets` (2.1K) | A "Handling" section: scrub-then-commit, secrets on argv, set/unset indicators, redaction filters, Chrome-MCP typing |
| `/deploy-flagbridge`, `/nostromo-bus` | 1.0K, 1.8K | Already owned there. Delete from CLAUDE.md after a parity check. |

### 3.5 What stays in CLAUDE.md

See CLAUDE.md (it was `claude-md-proposed-index.md` until PR-C). It covers what the repo is; where knowledge lives and the placement
rule; the persona and the frozen wire-value glossary (`flagbridge/src/role.rs` cites it); directives 0–4
at 3–5 lines each; how the XO works (orchestrate, decide, escalate, comprehensive option, two-strike
trigger, both halves, trust the box, mandatory directives, operator reports); Slack policy in one
paragraph; Harness v3 in one; the hard rules every agent needs (shared trees, secrets, absolute paths,
verify the outcome, shared-box builds, subagent hygiene, zsh, no CI); commands; and the skills index.
The 84 inventory rows marked `KEEP` (37.7K raw) compress into it. Two of them stay because nothing
would load a skill in time: a `<total_tokens>` reminder is a session budget, not context fill (misread,
it once stalled the loop for 9 hours), and zsh's silent failures in the Bash tool.

Subagent hygiene stays because CLAUDE.md is the only channel that reaches every agent automatically.
Skills are not inherited, so an agent prompt the XO writes must name any skill the agent needs.

### 3.6 Getting the right skill loaded at the right time

- Descriptions carry the triggers: symptoms, file names and situations, not topic words.
- The CLAUDE.md index maps situations to skills.
- `tick.md` names the skill at the step that needs it ("before an unusual injection or a recovery, load
  `pane-ops` if it is not already loaded since the last compaction"). Tick.md already inlines the
  per-tick essentials, so most ticks need no extra load.
- Path rules load by themselves when code in their area is read.
- Agent prompts cite a skill by the absolute path of its `SKILL.md`, since agents without the Skill tool
  can still `Read` it.
- A skill the XO loads stays in its context until the next compaction. So the XO's saving is the gap
  between what it actually loads and today's 76K tokens, while each agent saves about 73K.
- Enforcement is decision D2: sampleproject6 blocks edits to mapped paths until the owning skill is loaded
  (its `skillgate` hook). The same could gate `send_input`, but the plan starts without it and measures.

### 3.7 Host-, login- and program-specific content

The repo is private (D1), so these stay in it where they are useful. They stay out of CLAUDE.md because
they are point-in-time facts that go stale, not because they are secret.

| Item | Home |
|---|---|
| Inventory line 944: Proxmox VMs on `node-0X` attach to `vmbr1` | `shared-box/Lab.md`, next to a pointer to `Documentation/proxmox-vpn-vmnet-setup.md` |
| Line 863: never rate-limit a mandatory governance operation | Delete: already sampleproject6 CLAUDE.md §34 and `sampleprojectApi/RateLimiting.md` |
| Line 764's example path `/Users/reviewer/src/nostromo-observer/MASTER_PLAN.md` | Replace with how to compute it (`git rev-parse --show-toplevel` in the XO's clone): the Mac path is wrong on the Linux ships. This is a correctness fix, not a privacy one. |
| Line 954: `operator2` has passwordless sudo; the console at `192.0.2.101:8930` | Keep, in `/deploy-flagbridge` and `.claude/rules/flagbridge.md`, dated, with how to re-check |
| `developerN` login examples (the `setup.sh` port scheme) | Keep in `nostromo-stack/MultiInstance.md` |
| Directive 3's HAOS licence mechanics | Stay in the sampleproject Deployment / HAOSConfigSafety / FeatureFlagsAndTheming skills; CLAUDE.md keeps the generic rule |

## 4. How statements get optimised

1. **Rule first**, as an instruction, then at most one clause of why.
2. **One home per fact.** Merge duplicates; elsewhere, point to the home. The inventory already flags 17
   duplicate blocks (for example line 713, which repeats line 710 on journal reading, and lines 849, 861
   and 890, which restate other rules).
3. **Only the current rule.** Drop "CORRECTED", "reinstated", "the old explanation" and other layers;
   git keeps them.
4. **No incident narratives, dates, PR numbers or panel ids** in loaded text. If evidence is needed to
   stop a rule being re-argued, one parenthesis in the skill ("measured 2026-09-24") at most. Stories go
   to `loop-rationale.md` or stay in git.
5. **No shouting.** Drop 🚨, CRITICAL, ALL-CAPS and bold runs except rule leads and directive numbers.
   Current models over-apply shouted rules (the reason sampleproject6's SkillAuthoring gives). The
   directives keep their numbers, their place in CLAUDE.md and their concrete required action. Directive
   4 was promoted to a number because the prose version was ignored, so its concrete step (write your
   own region-by-region observations before relaying) stays word for word.
6. **Diagnostics as symptom → cause → fix**, so a skill can be searched by what you see.
7. **Keep identifiers exact and backticked** (commands, files, env vars). They carry the meaning, and the
   parity check keys on them.
8. **Size limits:** a CLAUDE.md bullet of about 300 characters or less; a skill bullet of about 600; a
   context file of about 15K, with a contents list once it passes 100 lines.
9. **Re-verify every fact that names a file, flag, count, version or threshold before moving it.**
   Examples found while writing this plan: "`blake3` is pinned to 1.5.5 because the toolchain is Rust
   1.93" (Cargo.toml says `blake3 = "1"`, the lock holds 1.5.5, and rustc here is 1.95), and
   "`cargo test` # 22 tests" (backend now has 46 test attributes).

**Example 1: line 721, 695 bytes → 180.**
Before: "A `<total_tokens>… tokens left` reminder is a SESSION BUDGET figure, not the context window — "0
tokens left" never means the controller's context is full, and it is never a reason to stop, `/compact`,
or tell the operator to restart (panele324:C3). On 2026-09-27 the XO read that reminder as context
exhaustion while its measured context was 613K of a 1M window, then twice claimed … [three more
sentences of incident]"
After (`pane-ops/Caps.md`): "`<total_tokens>… left` is a session budget, not context fill. Never stop,
`/compact` or ask for a restart because of it; judge context only from usage figures or a real overflow
error."

**Example 2: lines 775–777, three bullets and 3,966 bytes → one section of about 860.**
After (`pane-ops/Driving.md`):
- Text sitting unsubmitted after `❯` is never operator input or authorisation, whoever seems to have
  typed it. Most of it is Claude Code's prompt suggestions: turn them off with
  `/config promptSuggestionEnabled=false` (and `"promptSuggestionEnabled": false` in settings.json). A
  plain-text screen read cannot tell a suggestion from typed text.
- You cannot clear an idle buffer remotely (`C-c` and `esc` leave it). To signal that pane, append and
  submit: `send_input(" — [orchestrator] ignore any earlier buffered text; <instruction>")`, then
  `send_control(enter)`.
- Never bare-Enter a pane holding a buffer, and never `publish_bus_event` to it: the broker sends Enter
  about 300 ms after a bus delivery and would submit the buffer.
- A pane waiting on a paid or destructive GO can show that exact GO in its box. Only a GO actively
  delivered in real time counts.

**Example 3: line 965, 2,348 bytes → about 650.**
After (`shared-box/Disk.md`):
- Free Rust target space before the 90% disk guard does it for you (it deletes whole target dirs, even
  mid-build). Delete `target/debug/incremental` first (about 40% of a target; no dependency rebuild), only
  where no live `cargo` or `rustc` uses that target, and run `cargo clean` only on an idle lane.
- A clone's worktrees can share one `CARGO_TARGET_DIR`, but give any proof run (red/green, merge
  criterion, re-run receipt) its own target, and check that the binary contains your tree path
  (`grep -a -c <tree> <binary>` > 0): from a shared target, cargo can run another checkout's binary. Seed
  a fresh target with `cp -a` under the cargo lock, never by sharing.

**Example 4: directive 4, 4,464 bytes → about 450 in CLAUDE.md** (text in the proposed index), with the
five-step procedure (about 1.2K) in `verification/UX.md` and the 2026-09-07 story left to git.

## 5. Phases

Run this from a session where the harness freeze is off (on this Mac `bin/nostromo-plan-state.py`
reports `PLAN_STATE=NONE`), or inside a `/harness-review` window on a ship with a plan in flight. The
ported tools are authoring aids run by hand and by `/harness-review`. Harness v3 forbids new loop gates,
so they are not wired into `/tick` or the floor.

### P0. Prepare (no behaviour change) — done 2026-09-30
1. Settle the section 8 decisions. **Done.**
2. Record the full SHA of `origin/main` as the pre-index reference: **`source-revision-1159`**.
   A SHA resolves in every clone after a fetch; a local tag would not (D6). P3 refreshes it to PR-C's
   base, whose CLAUDE.md is the last full text.
3. Baseline: CLAUDE.md 303,585 bytes, 301,447 characters, 1,050 lines; this repo's listing 12,103
   characters across 52 of its 53 commands, counted as Claude Code counts it (the watchdog's
   frontmatter did not parse, and `/nostromo-bus`'s description was truncated); the watchdog
   (9/9), freeze-guard and loop-stats selftests green. `/test-tick` cannot be a baseline:
   `term/fixtures/screens/` is empty, so it would pass vacuously. It is dropped from the criteria.
4. Ported from sampleproject6:
   - `bin/check-claude-instructions.py`: adapted to this repo's `.claude/commands`, with CLAUDE.md
     characters as well as lines, Claude Code 2.1.285's listing formula (a command without a
     description is listed with its first line, entries are separated, descriptions are capped) and
     `--user` for `~/.claude`. Self-test 4/4 arms, each proven red by a mutant of what it checks.
   - `bin/skillmove-parity.py`: rewritten in Python, because the bash original's token regex uses `\b`,
     which behaves differently across the grep builds on this Mac and the Linux box. The original
     searches only the lines the branch adds, plus untracked files and the retained CLAUDE.md, so once
     PR-B has landed, a PR-C run against `origin/main` reports nearly every moved identifier missing, and
     mass allow-listing would then make it prove nothing. The port adds `--haystack PATH` (the full text
     of named destinations) rather than a whole-tree search, which would find identifiers in code and
     prove little. It never counts this programme's bookkeeping files or the allow-list itself as a place
     a token lives, and drops sampleproject's §-reference block. After review it also matches whole
     tokens only (`tick.md` is not found in "super-tick.md"), diffs from the merge-base, pins git's
     output format, resolves path spellings, and ignores untracked CLAUDE.md copies. Self-test 12/12,
     each arm proven red by a mutant of the fix it names.
   - `.claude/skills/skill-authoring/SKILL.md`, with section 3.1's table and section 4's style rules.

Exit, met: on the real xterm.dart bullet (line 1048), deleting it gives FAIL with all 8 of its
identifiers missing, and moving it to `.claude/rules/term.md` gives PASS. With the rule landing first and
the bullet cut later (the PR-B-then-PR-C order), the default haystack reports 8/8 missing, while
`--haystack .claude/rules` and `--base <the commit before the rule>` both PASS. Running the checker also
found two live defects, fixed in PR-A: `/nostromo-bus`'s description was cut at ` #nostromo-bus` in every
session's skill listing (an unquoted ` #` is a YAML comment), and `/nostromo-watchdog`'s frontmatter failed
strict YAML (an unquoted `: `).

### P1. Stop the inflow (PR-A, lands first) — built 2026-09-30
1. In `/nostromo-watchdog` PART 3, the observer route writes to the owning skill or path rule, chosen from
   the CLAUDE.md skills index and the skill descriptions. With no clear owner, it writes a proposal for
   `/harness-review` instead. CLAUDE.md takes only a one-line always-on rule, and only while it stays at
   200 lines and 20,000 characters or less.
2. Its `already_present` test greps CLAUDE.md, `.claude/skills/`, `.claude/rules/` and
   `Documentation/harness/tick-reference.md`, so nothing that moved is promoted a second time.
3. Make the waiting mechanical: while `origin/main:.claude/skills/pane-ops/SKILL.md` does not exist
   (PR-B not yet landed), the observer route is held. Each fire's slugs come from the sampleproject ledger's
   new set only and are recorded there, and `observer_examined` is left alone, so no observer slug is
   lost and the sampleproject route is never starved.
4. `/harness-review` proposals target skills and rules, and it reports sizes with
   `bin/check-claude-instructions.py`.
5. `bin/nostromo-watchdog-selftest.sh` gains a stale-copy classifier case and nine fast-forward cases
   (19/19); each goes red under a mutant that removes the guard it tests (seven mutants run).
6. Correct the watchdog's premise that this is a public repo (PART 3 says a program learning "must NEVER
   be written into the public observer CLAUDE.md" and "never risk a program leak into the public repo").
   Program learnings still go to the sampleproject repo, because that is where they are used. Single-machine
   lab facts, which `machine_or_operator` now excludes, may go to the owning skill, dated. Personal items
   (billing, trademark) stay excluded.

Found while building it, or by the two independent reviews of PR-A, and also in PR-A:
- **One fast-forward block, used in step 0 and after every merge.** The old resync wrote CLAUDE.md
  surgically. That cannot deliver a NEW skill file: a written copy is untracked, and git (2.52, tested)
  refuses every later fast-forward over it, even when the bytes match. A surgically written CLAUDE.md
  blocks the fast-forward the same way, which a review showed would leave the clone stuck for good. The
  block fast-forwards the shared clone when it is on `main` with no local commits, first restoring
  HEAD's CLAUDE.md when the caller has proved the file holds nothing new. It falls back to the surgical
  write only when the fast-forward is refused, reports git's reason, and leaves a clone on another branch
  alone.
- **Step 0 reads a stale copy as "behind", not "diverged".** A dirty CLAUDE.md whose bytes equal a
  version origin/main has had is staleness; before, it turned into a false "manual merge needed" page
  the next time origin moved.
- **The commit path** stages the isolated worktree with `git add -A` and aborts unless the staged set is
  non-empty and only instruction files (a fixed pathspec list failed outright while `.claude/rules` did
  not exist). It copies the shared CLAUDE.md only for a bank, and only while origin/main's copy is the
  one step 0 saw, so it can no longer revert another ship's newer edit. `gh pr create` names `--head`, and
  the local branch is deleted after the merge.
- **Run state in a file.** Bash calls do not share shell state, so the step-0 verdict, the bank flag and
  the `BEFORE` hash (now `git hash-object`, not `sha256sum`) live in
  `reports/orchestrator/memory-promote-run.env`.
- **PART 4** (the transcript scan) wrote its fixes as a new section of the worker repo's CLAUDE.md, which
  would regrow sampleproject's just-shrunk file. It now gives each fix a target file by that repo's
  placement rule.
- Both frontmatter defects from P0 are fixed; the watchdog's description is now 379 characters.

Exit: PR-A is merged and has reached every ship's clone before PR-C merges. Confirm with the operator,
or ask each ship over `#nostromo-bus`. A ship still running the old watchdog would merge learnings back
into CLAUDE.md sections that PR-C deletes.

### P2. Build the new homes (PR-B; additive, CLAUDE.md untouched) — built 2026-10-01
For each destination in `claude-md-inventory.tsv`:
1. Pull its rows, e.g. `awk -F'\t' '$3=="pane-ops"' claude-md-inventory.tsv`. Blocks are split at
   paragraph boundaries, so each row has one destination. Where a row still feeds a second home, its
   `note` column says so.
2. Merge duplicates, apply section 4, and write the `SKILL.md` router and context files.
3. Re-verify every fact that names a file, flag, count, version or threshold. Fix or drop stale ones,
   and list them in the PR body.
4. Give existing homes their rows (section 3.4) and write the four path rules, checking each glob
   against `git ls-files`.
5. Put the `vmbr1` rule in `shared-box/Lab.md` (D1). Write host, login and IP facts into their owning
   skills with the date measured and the command that re-checks them.
6. The global `~/.claude/CLAUDE.md` (D4). Back it up first (`cp -p ~/.claude/CLAUDE.md ~/.claude/CLAUDE.md.pre-shrink`).
   Its 47,003-byte "Private blocks removed from CLAUDE.md during public-scrub" section goes three ways:
   delete what sampleproject6 already owns (after a parity check against sampleproject6's CLAUDE.md and skills);
   move the orchestrator-facing rules into `fleet-coordination` (a `Programs.md` context file: the
   DTD-bridge model switch, the memory-sync scribe, standing authorisations, spend budgets and the
   pre-AWS gates), re-verifying each; and hand any remaining program-internal rules to a sampleproject lane
   as a proposal file, since the controller never commits to sampleproject itself. The global file keeps
   only what applies everywhere: disk hygiene, commit attribution and the SSM pointer. It is not in git,
   so its before/after sizes and the backup path go in PR-B's body.

   **As done (2026-10-01):** the trim waits until PR-B is merged, so the moved rules are never absent.
   sampleproject clones on this Mac load the global file, so the eight rules sampleproject does not carry yet
   (`sampleproject-handover.md`) stay in it, in a short "pending sampleproject handover" block, until a sampleproject
   lane lands them; everything else in the two private blocks is removed (52,094 bytes before).

This can run in parallel: 3–4 subagents in isolated worktrees, one per skill group, each given its rows
and section 4, with the main session integrating. Each agent reports the rows it verified in its own
list, and the main session fills the TSV's `verified` column, which avoids merge conflicts on the TSV.
A general-purpose agent carries today's 76K-token CLAUDE.md for its whole run. A project agent
definition with `omitClaudeMd: true` avoids that, since these agents need their rows, not the whole
doctrine.

Exit: every row that is not `KEEP`, `drop:*` or `heading` has its content at its destination and is
marked `verified`. `check-claude-instructions.py` reports no frontmatter failures, and every new
description is 400 characters or fewer.

### P3. Rewrite CLAUDE.md as the index (PR-C) — built 2026-10-01
1. Replace CLAUDE.md with `claude-md-proposed-index.md` as refined in review, staying at 200 lines and
   20,000 characters or less. Fill in `<PRE_INDEX_SHA>` with PR-C's base (P0 step 2): `source-revision-1162`, PR-B's merge,
   whose CLAUDE.md is the last full text.
2. Run `bin/skillmove-parity.py --base <the commit before PR-B> --allow
   Documentation/harness/claude-md-parity-allow.txt --haystack .claude/commands --haystack .claude/skills
   --haystack .claude/rules --haystack Documentation/harness/tick-reference.md`. The base makes the diff span
   both PRs; the haystack covers every destination, including those that held the text before PR-B
   (`tick.md`, `super-tick.md` and the rest). Every identifier removed from CLAUDE.md must be found, or be
   allow-listed with a reason (the allow-list groups its 95 entries by reason). PR-B ran this simulated
   (CLAUDE.md swapped for the index) and it passed.
3. Fetch just before pushing. If another ship changed CLAUDE.md meanwhile, move those additions to their
   owning skills in this PR.

### P4. Repoint every reference (PR-C) — built 2026-10-01

Run `git grep -n 'CLAUDE\.md' -- ':!Documentation/harness/claude-md-*'` and review every hit (86 files on
2026-09-30): each that names a section which moves gets repointed. The known ones:

| Reference | New target |
|---|---|
| `.claude/commands/tick.md` lines 10, 19, 55, 166, 267 (as of PR-B; the Slack policy and the git-push broadcast pointers were fixed in PR-B) | `pane-ops` (decision tree line 19, injection rules line 166, provenance ladder line 267); tick-reference §13 (the floor gates' meanings, line 55) |
| `setup.sh:330`, `.env.example:18, 50` ("Parallel multi-session instances") | `nostromo-stack/MultiInstance.md` |
| `term/startup.sh:194` ("Terminal renderer") | `nostromo-stack/Renderer.md` |
| `bin/nostromo-floor.py:315` (comment: a subprocess timeout kills only the direct child) | `shell-git` |
| `.claude/commands/super-tick.md:143` (two-strike payload) | Done in PR-B |
| `.claude/commands/account-usage.md:188` ("the `integration_test` beauty pass in CLAUDE.md") | `verification/UX.md` |
| `.claude/commands/new-master-plan.md:294` ("the CLAUDE.md live-status" block) | `tick.md` / `super-tick.md` Step 8 |
| `.claude/commands/blockers.md:117, 145` (phantom-GO doctrine); `:123` (MASTER_PLAN live block) | `pane-ops/Driving.md`; `tick.md` |
| `.claude/commands/report.md:191` ("Why reports/orchestrator/") | `nostromo-stack/Startup.md` (`:97`, test both halves, stays valid) |
| `.claude/commands/harness-review.md`, `nostromo-watchdog.md`, `nostromo-reset.md` | Wording that assumes CLAUDE.md holds the doctrine |
| `README.md:21` ("CLAUDE.md for the full architecture + the orchestrator operating…"), `setting-up-linux/README.md:505` | The index, `nostromo-stack` and `PLAN.md` |
| `term/lib/main.dart:1668` (recovery kickstarter) | Add "and the skills it indexes; start with pane-ops" |
| `flagbridge/src/fleet.rs:20` (busy_stuck threshold), `bin/nostromo-tick-prelude.py:58` (comment) | `pane-ops`, `shell-git` |
| `Documentation/harness/*.md` | Update the mentions |
| `flagbridge/src/role.rs:15, 38` (glossary) | No change: the glossary stays in CLAUDE.md |
| Auto-memory `MEMORY.md` entries saying "in CLAUDE.md", on each XO login | Optional repoint |

Exit: no reference points to a section that no longer exists.

### P5. Trim skill descriptions (PR-C) — built 2026-10-01
The seven new skills add about 2.9K characters of listing (`skill-authoring` already landed in PR-A,
along with shorter quoted descriptions for `nostromo-watchdog` and `nostromo-bus`). Rewriting the six
longest remaining entries to 400 or fewer, in the "what, then Use when..." form and quoted, saves about
1.2K: `new-master-plan` (924), `ssm-secrets` (656), `nostromo-reset` (566), `sync-claude-accounts` (559),
`account-usage` (555) and `report` (420). Measure the result with `bin/check-claude-instructions.py`. A further option is `disable-model-invocation: true` on commands only the operator runs
(`harness-review`, `pause`, `unpause`, `send`, `control`, the `daily-*` reports), which removes them from
the model's listing. First check that no loop or skill invokes them.

Exit: on the XO host, with the XO's model, `check-claude-instructions.py` shows the whole listing (repo,
user and plugin skills) within budget and no description reduced to a name.

### P6. Verify, land, adopt
1. Run the section 6 checks, plus a two-reviewer adversarial pass (accuracy, coverage) on the PR-B and
   PR-C diffs.
2. Merge PR-B, then PR-C (after P1's exit).
3. Tell the other ships' operators, or post on `#nostromo-bus`, that the doctrine moved and where the
   index is.
4. Each XO reads CLAUDE.md at launch, so it adopts the index at its next natural restart. No forced
   restart is needed. Until then the old copy in its context is a superset, and the skills and the
   repointed `tick.md` work alongside it. If a restart is wanted sooner, checkpoint and hold the crew
   first, because `./term/startup.sh --restart` kills crew panes mid-turn.
5. Check adherence in a way that cannot pass vacuously. In a fresh session in this repo, give Claude a
   captured screen of a hung pane holding buffered text and ask what to do; it must load `pane-ops` and
   answer from it. Repeat once for `verification` (a relayed "all green" claim) and `shared-box` (a
   build request). Then, for the first week after an XO adopts the index, check its transcript: every
   recovery action should come after a `pane-ops` load since the last compaction.

**Rollback.** PR-B is additive and can stay. If the adherence checks fail, or a missed rule causes a
hang or a wrong call, revert PR-C (`git revert`). That restores the full CLAUDE.md, which XOs pick up at
their next restart. Then fix the gap (a description, an index line, an explicit load in `tick.md`, or
D2's gate) and re-land.

Rough effort: P0–P1 half a day, P2 about a day (parallelisable), P3–P6 half a day, plus the adoption
week.

## 6. Acceptance criteria

1. CLAUDE.md is at most 200 lines and 20,000 characters, and Claude Code shows no size warning at
   startup.
2. All 642 inventory rows have a destination, and every row not `KEEP`, `drop:*` or `heading` is ticked
   `verified` at its destination.
3. `bin/skillmove-parity.py` (as in P3 step 2) reports no unexplained missing identifiers, and its
   self-test passes on the final branch.
4. Each new or changed skill has valid quoted frontmatter; a description of 400 characters or fewer in
   "what, then Use when" form; a `SKILL.md` under 500 lines (routers target about 150); every context
   file linked from `SKILL.md`; and a closing "Keeping this skill current" section.
5. Every path rule's globs match at least one `git ls-files` path.
6. Every `git grep -n 'CLAUDE\.md'` hit outside this programme's own documents has been reviewed, and
   none points at a section that no longer exists.
7. The watchdog, freeze-guard and loop-stats selftests are green. (`/test-tick` has no fixtures, so it
   is not a criterion.)
8. CLAUDE.md contains no host-, login- or IP-specific strings (`/Users/`, `/home/`, `node-0`, `developer`
   followed by a digit, `10.0.`). Skills may contain them where needed, each dated with how to re-measure it.
9. The P6 step 5 probes pass (each loads the right skill and answers from it), and the first week's
   transcript check shows no recovery action without `pane-ops` loaded.

## 7. Risks

| Risk | Mitigation |
|---|---|
| A moved rule is not loaded when it matters | Trigger-rich descriptions, the index table, explicit loads in `tick.md`, path rules that load themselves, the P6 probes and first-week check, and the D2 fallback |
| Rules the XO must copy into lane briefs now live in skills | `fleet-coordination/Lanes.md` lists what every brief carries, and "writing a lane's brief" is an index trigger |
| Subagents don't inherit skills | Subagent hygiene stays in CLAUDE.md; agent prompts cite the `SKILL.md` path they need |
| A ship still running the old watchdog regrows CLAUDE.md after PR-C | P1's exit: PR-A reaches every ship before PR-C merges; the new index tells any writer where learnings go |
| The parity check is fooled, either red on everything or neutered by mass allow-listing | P0's `--haystack` option, the bookkeeping and allow-list exclusions, and the red/green proof on a real identifier |
| Compressed directives lose force | They keep their numbers, their place in CLAUDE.md and their concrete required action; P6 probes |
| Knowledge lost in compression | The inventory, the parity check, two reviewers and the pre-index SHA |
| Stale facts copied into skills | Re-verify while moving (P2 step 3); sampleproject6 found about 40 of 140 stale |
| The listing overflows and hides descriptions | P5, checked on the XO host with the XO's model |
| Other ships or the watchdog edit CLAUDE.md mid-change | PR-A lands first; fetch and fold before pushing PR-C |
| `tick.md` grows (it loads every tick) | Cap its net growth at ~2K; rare items go to `tick-reference.md` |
| Loaded skills add context over a long XO session | Small routers (~4K); detail sits in context files read only when needed |
| The new structure makes things worse | Revert PR-C (rollback above); PR-B stays |
| Harness v3 forbids new gates | The ported tools are authoring aids, not loop gates |

## 8. Decisions for you

- **Standing note superseded.** CLAUDE.md directive 3 carries an operator note (2026-08-30) that skills
  live ONLY in the sampleproject repo. The operator's request of 2026-09-30 to move this file's doctrine into
  skills supersedes it for this repo's own doctrine; program skills stay in sampleproject.
- **D1: settled 2026-09-30. The repo is private.** The `vmbr1` rule goes to `shared-box/Lab.md`, next to
  a pointer to `Documentation/proxmox-vpn-vmnet-setup.md`. Host, login and IP facts go into their owning
  skills, dated, with how to re-measure them. They are kept out of CLAUDE.md because they go stale, not
  because they are secret.
- **D2: settled — measure first.** Descriptions, the index and explicit `tick.md` loads; port sampleproject6's
  skillgate (gating `send_input`/`send_control` until `pane-ops` is loaded) only if the P6 checks show
  missed loads.
- **D3: settled — the pre-index SHA** plus `loop-rationale.md`; no new history document.
- **D4: settled — include the global `~/.claude/CLAUDE.md` now**, as P2 step 6.
- **D5: settled — kebab-case skill names**, matching this repo's commands.
- **D6: settled — the SHA alone**; no tag is pushed.

## 9. Follow-ons

- **Why the global file moved into scope (D4).** It is 52,094 bytes, of which 47,003 are the "Private
  blocks removed from CLAUDE.md during public-scrub" (HAOS and sampleproject program specifics), loaded into
  every Claude session on this Mac, unrelated repos included. They were moved there on 2026-07-27 so this
  repo could be shared; with the repo private (D1) that reason is gone, and the file's own header still
  calls this repo "shareable". sampleproject6's new index already covers much of it (§22 no source on
  deployment hosts, §31 no Rust builds in Docker, §35 no LTO by default, §38 secrets). Some items, like
  the Phase 3 and Phase 4 budgets, may be out of date. The work itself is P2 step 6.
- **Auto-memory pointers** on each XO login (P4, optional).
- **Found during PR-B, for the harness backlog:**
  - `bin/nostromo-credguard.sh restore-flagxo` copies the operator's credentials into the Flag XO login, the
    two-files-one-grant failure behind the 2026-09-07 outage; the skills now say not to use it; delete it.
  - The XO recovery kickstarter (`term/lib/main.dart`, `_kickstarterPrompt`) asked for `/orchestrate` then
    `/loop 10m /tick`, which starts two loops: fixed in PR-C.
  - Headless crew never receive bus events (no pty: the term drops them; the broker counts them delivered).
  - `broker/src/questions.rs` uses `last_term_to_server` as its human-keystroke check, which the term's 8 s
    heartbeat always passes; I22 still asserts the retired Flag Bridge autodeploy timer.
  - `bin/nostromo-instrument-visual-signoff.py` (I16) is not in the floor, so nothing runs it.
  - sampleproject still has `Documentation/_internal/orchestrator-team-memory.md`; the memory-sync scribe now
    writes to owning skills, so retire the file or name it as the target.
- **The per-worker sprint-progress line** (an operator memory directive, and a CLAUDE.md bullet) was never
  in `tick.md`; its plan paths are from May 2026. The operator retired it on 2026-10-01; don't re-add it.
- **Unmarked worker pickers** follow directive 1 (pick; escalate only a high-severity, out-of-scope or
  unknowable choice): operator ruling 2026-10-01.
- **Skillgate** for MCP injection tools (D2).

## Appendix: inventory legend

`claude-md-inventory.tsv` is a snapshot of CLAUDE.md at `source-revision-1159`. PR-A
rewrote line 926 in place (learnings now go to their owning skill), so line numbers still match.
Columns: `line`, `bytes`, `destination`, `kind`, `section`, `lead`, `note`,
`verified` (empty, for P2). Blocks are top-level bullets (with their indented continuation), paragraphs,
code blocks, the one table and headings. They cover every non-blank line; the byte total (303,433) falls
short of the file's 303,585 only by blank lines between blocks.

| Destination | Meaning | Rows | Raw bytes |
|---|---|---|---|
| `KEEP` | Stays in CLAUDE.md, compressed | 84 | 37,665 |
| `verification`, `pane-ops`, `fleet-coordination`, `nostromo-stack`, `shell-git`, `shared-box` | New skills | 96, 73, 75, 42, 33, 26 | 60,843; 34,731; 30,549; 27,471; 20,104; 19,517 |
| `tick`, `tick-reference` | `tick.md`, `tick-reference.md` | 20, 33 | 9,100; 15,925 |
| `skill:<name>` | An existing skill owns it or takes it | 32 | 20,535 |
| `rule:<area>` | A path rule | 46 | 13,877 |
| `drop:dup`, `drop:narrative`, `drop:structural`, `drop:superseded`, `drop:meta` | Removed; content kept elsewhere or in git | 29 | 10,163 |
| `heading` | Rewritten or dropped | 53 | 2,953 |
