# NOSTROMO

**An autonomous supervisor for a fleet of Claude Code sessions on one developer box.**
It keeps four or five workers shipping unattended, on your own Claude Max subscriptions.

`Rust + Flutter` · `macOS + Linux` · `Claude Code CLI` · `BYO Max subscription` · `Loopback-only broker`

> Internal tool · Claude Code fleet supervisor · fact sheet 2026-09-05
> Source: [RESEARCH.md](RESEARCH.md). Tests green on that checkout: broker 112, flagbridge 21.
> Sections 1-3 and 5 are capability claims, not performance claims: no comparative throughput figures
> exist for NOSTROMO or for any tool it was compared with. Section 4 is the one measured section — the
> fleet's own output on `ExampleOrg/sampleproject`, the repository behind ExampleOrg, counted from two
> independent sources. It is a claim about volume and shape, not speed.
> The five sections are the five pages of BROCHURE.pdf (original binary export withheld), which is the designed
> rendering of this document; edit both together.

---

## 1. What it does that no open-source tool does

Compared against 181 open-source and commercial tools on 2026-09-04. Twenty-two were read in
depth, and each claim below was re-verified against their code or documentation.

### Watches unattended, and recovers in the same pass

A controller session reads every worker every 10 minutes, classifies it (idle, stuck, permission
prompt, drifting, context full, rate-limited, usage cap reached) and recovers it in the same pass.

*Nearest open source:* agent-deck runs an LLM conductor on a 15-minute heartbeat, but idle is a
terminal state. Gas City restarts on a rules reconciler only.

### Decides workers' questions by written doctrine

Asked "which approach?", the controller chooses: the larger scope over deferral, no shortcuts, and a
research pause after two failed attempts. It does not page a human.

*Nearest open source:* none. agent-deck's policy escalates design decisions by default; repomon
refuses decision-class questions by design.

### Runs one plan, stops when it is done, audits itself hourly

One plan file defines the work, and a finished plan idles the fleet instead of inventing follow-on
work. An hourly pass audits each worker against that plan, adversarially re-checks its own findings,
and steers the 10-minute loop.

*Nearest open source:* task boards (Paperclip, Multica) and tracker loops (Symphony). None has a
stop-when-done oracle or a self-audit.

### Governs quota from inside the supervisor

Per-account Claude Max 5-hour and weekly usage with reset countdowns, plus credential failover
between accounts, proven against headless workers and shipped in manual mode.

*Nearest open source:* claude-swap rotates accounts off the same undocumented usage signal, and is
more battle-tested at it. Nothing couples that rotation to a supervisor.

### Guards every injected keystroke, server-side

The broker refuses input to the controller, to a paused worker, to one a human typed into within the
last 60 seconds, or to one not yet ready, in that precedence order. Type into any worker and the
supervisor backs off.

*Nearest open source:* human-in-the-loop primitives are common; this precedence is not.

### Is operated from Slack, and across hosts

Drop a plan into Slack and it becomes the current plan; questions are asked and answered there. Flag
Bridge runs several fleets, each on its own host and its own repositories, over pinned TLS, with an
observe-only fleet AI.

*Nearest open source:* chat bridges (Multica, agent-deck) and host aggregators (Harness Remote,
Happy) exist. None steers a running fleet.

### What it is not

- **Not a product.** A private repository run by one operator, for internal use.
- **Not benchmarked.** No throughput figures exist for it, or for any tool it was compared with.
- **Not multi-agent.** Claude Code is the only coding agent it drives; workers bill to a Max
  subscription, never an API key.
- **Not free of terms risk.** Multi-account failover sits in a grey area, so it ships in manual mode.

---

## 2. Why the fleet keeps moving

### Where the time goes when nobody is watching

| Event | NOSTROMO | agent-deck | Gas City | Boards (Paperclip, Multica) | Multiplexers (herdr, Orca, Paseo, `--bg`) |
|---|---|---|---|---|---|
| **Worker finishes a step** | Re-tasked from the plan in the next 10-minute pass. | Idle is final; the heartbeat reacts only to waiting children. | Idle-timeout restart; work comes from the ledger, not a plan. | Takes the next issue a human or an automation queued. | Waits for a human; a `--bg` session stops after ~1 h unattached. |
| **Worker asks "which approach?"** | The controller decides by doctrine in the same pass. | Answers where safe; design choices go to a human. | No adjudicator; a rules reconciler only. | Multica removes the question tool; Paperclip asks a human. | A human. |
| **Worker hangs mid-turn** | Detected within two passes; interrupt, diagnose, escalate last. | Nudges a waiting child after 10 min; self-heal only observes. | No stall detection; idle-timeout restart; quarantine at 5/h. | Paperclip surfaces silence but no longer acts; Multica watchdogs at 2 h. | Status flips to blocked for a human; nothing acts. |
| **Usage cap reached** | Park; re-kick every worker at reset; manual account failover. | Detected; nothing waits or rotates automatically. | Sleeps on the rate-limit screen. | Paperclip: read-only quota with back-off. | Auto-continue at reset, interactive sessions only. |

### Rate — why the gap between steps is bounded

- Policy, not hope: no worker may be left idle or hung at the end of any 10-minute pass, so the gap
  between steps is bounded by the pass, not by when a human next looks.
- Each failure class has a scripted recovery, and reactivations are capped at two per pass because
  simultaneous turn-starts trip the shared rate limit. Learned once, then encoded.

### Quality — why autonomy does not mean more mess

- One plan and a stop: `MASTER_PLAN.md` is the only definition of work, and a finished plan idles the
  fleet instead of inventing follow-on work.
- An hourly pass audits each worker against the plan and adversarially re-checks its own findings;
  two failed attempts force a research pause, not a third variant of the same idea.
- No buffered or on-screen text counts as operator authorization until its provenance is proven, and
  every injected keystroke is guarded and audited.

*Nearest open source:* no_human and Omnigent adversarially review each task's diff. Nothing audits
plan fidelity across a fleet on a cadence.

### Cost — why it costs a subscription, not a token bill

- Every pane is forced onto Max subscription auth with API keys stripped from the environment, so a
  worker-hour costs the flat subscription, never per-token. Under the terms, failover stays manual.
- It tracks the 5-hour and weekly windows, parks at the cap and re-kicks at reset. Heavy fan-outs now
  wait for the hourly pass, after one startup burst burned a 5-hour window in about 20 minutes.
- Overhead is one controller pass per 10 minutes plus an hourly audit. What boards and multiplexers
  leave off the invoice is the human at the keyboard.

### What this does not prove

Output has since been counted, and §4 sets out what it does and does not settle. It is not a speed
result: the weekly series ramps smoothly across v1's arrival and plateaus at v2's, so no step change
is claimed. What it does establish is volume and shape — 5,887 PRs in 139 days, a fifth of them
merged between midnight and 07:00, 631 of them landing within a minute of another, and a body of work
that at this operator's own pre-fleet velocity would have taken five to nine years.

Operator hours are the quantity that would close the loop on *this* section's claims, and they were
never recorded. Idle minutes recovered, false nudges and controller tokens per pass are likewise
unmeasured, though all are derivable from the decision logs NOSTROMO already writes.

---

## 3. How the field lines up

**F** full, and autonomous where NOSTROMO's is autonomous · **P** partial or human-in-the-loop ·
**–** absent. Ratings are from [RESEARCH.md §2.4](RESEARCH.md); each was deep-read and re-verified.

| Project | Licence | Status (2026-09-04) | Supervisor | D1 | D2 | D3 | D4 | D5 | D6 | D7 | D8 | D9 | D10 | D11 | D12 | D13 | D14 | D15 | Weeks* |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| **NOSTROMO** | private | active | ai+rules | F | F | F | F | P | F | F | F | F | F | F | P | F | F‡ | P | — |
| Claude Code 2.1.260 native† | proprietary | GA core; fleet surfaces preview | human | P | P | P | – | P | P | P | P | P | P | P | – | P | P | P | 14–22 |
| herdr | Apache-2.0 (was AGPL) | active, 35.3k★ | human | F | – | P | – | P | – | – | P | P | P | P | – | P | F | P | 14–20 |
| Gas Town | MIT | frozen 2026-07-23, 17.9k★ | ai+rules | P | P | P | P | F | F | P | P | P | P | F | P | P | F | P | 10–16 |
| amux | MIT + Commons Clause (not OSI) | active, 383★, 1 maintainer | rules | F | – | P | P | P | P | P | P | P | P | F | P | F | P | P | 10–14 |
| awslabs cli-agent-orchestrator | Apache-2.0 | active, ~1.2k★ | ai (no loop) | F | – | P | – | P | P | P | – | P | P | P | – | P | P | P | 14–22 |
| Untrivial Agent Orchestrator | Apache-2.0 | active, 10.9k★ | rules | P | F | P | – | P | P | P | P | P | P | P | P | P | F | P | 16–24 |
| Paperclip | MIT | active, 80k★ | ai+rules | – | F | P | – | P | F | P | P | P | F | F | P | F | F | P | 15–20 |
| Multica | "Multica License" (not OSI) | active, 48.9k★ | rules | – | F | P | – | P | F | P | P | P | F | F | P | F | F | P | 14–18 |
| repomon + repomind | Apache-2.0 | active, 17★, bus factor 1 | ai+rules | F | – | P | – | P | P | P | P | P | P | P | P | F | F | P | 12–18 |
| oh-my-claudecode | MIT | active, 39k★ | ai+rules (in-session) | P | – | P | P | P | P | P | P | P | P | P | – | P | P | P | 25–35 |
| Paseo | Apache-2.0 | active, 16k★ | human | P | F | P | – | P | P | – | P | P | F | P | – | F | F | P | 8–14 |
| OpenAI Symphony | Apache-2.0 | preview, Codex-only, 27k★ | rules | – | P | P | – | – | P | – | P | – | P | P | – | P | P | P | 25–35 |
| Claude Code Agent Farm | MIT + rider (not OSI) | maint.-only, 916★ | rules | P | – | P | – | P | P | – | – | – | – | P | – | P | P | – | 20–30 |
| claude-swap | MIT | active, 2.3k★ | rules | – | – | P | – | – | – | – | **F** | – | – | P | – | P | P | – | 22–30 |
| Harness Remote (+Happy) | Apache-2.0 | active, 326★ | human | – | P | – | – | – | – | – | – | P | P | P | – | P | P | P | 26–34 |
| agent-deck | MIT | active, 837★, 1 maintainer | ai+rules (15-min conductor) | P | – | P | P | P | P | – | P | P | F | P | P | F | F | P | 10–16 |
| Gas City (Gas Town successor) | MIT | active, ~1.2k★, 703 open issues | rules (30 s reconciler) | P | P | P | – | P | P | P | P | P | F | P | P | F | F | P | 12–16 |
| Omnigent | Apache-2.0 | active, 9.7k★ | ai+rules | F | F | P | P | P | P | P | P | P | F | P | P | F | F | P | 11–17 |
| Orca (+cmux, Superset) | MIT | active, 61.6k★ | human (opt-in agent plane) | F | P | P | – | P | P | – | P | P | F | P | P | F | F | P | 12–18 |
| no_human | MIT (+trademark) | active, 257★, solo author | ai+rules (headless factory) | – | F | P | P | – | P | P | P | – | P | P | – | P | P | P | 14–18 |
| cc-switch (+sub2api) | MIT | active, 131k★ | none (config switcher) | – | – | – | – | – | – | – | P | – | – | P | – | P | – | P | 25–35 |

**Dimensions.** D1 pty control of interactive TUIs · D2 headless stream-json driver · D3 autonomous
hang-taxonomy loop · D4 doctrine-driven picker adjudication · D5 cross-clone git coordination ·
D6 plan-driven operation + fleet memory · D7 hourly adversarial plan audit · D8 quota tracking +
multi-account failover · D9 server-side injection guards + human hand-off · D10 two-way Slack /
remote viewer / fleet console · D11 hook-fed observability UI · D12 box-resource governance ·
D13 local-first, self-hosted, BYO subscription · D14 multi-repo slots / parallel instances ·
D15 remote session settings (effort, model, renderer).

\* Weeks: the deep-read agents' estimate of engineer-weeks to reach NOSTROMO's unattended-fleet
behaviour starting from that project. An order of magnitude, not a quote.

† Claude Code 2.1.260 native: `--bg`, agent view, agent teams, SendMessage, Remote Control.
Proprietary, included as the baseline every alternative sits on.

‡ NOSTROMO D14: any-repo slots, per-login parallel stacks and Flag Bridge multi-fleet are shipped;
the per-slot port and database registry is still planned.

Star counts as rendered on GitHub, 2026-09-04.

---

## 4. Pull request statistics

Pull requests merged into `ExampleOrg/sampleproject` — the repository behind ExampleOrg and HAOS — across the
whole time NOSTROMO has been operational, in both versions. The figures below measure volume and
distribution, not speed.

**Windows.** v1 — the observer — was built and running on 2026-04-20 (whole stack committed that
day; its own prompt-log mirror starts the same day). v2 — the orchestrator — landed 2026-05-11
(`source-revision-0031`). Everything before 2026-04-20 is the unassisted baseline.

### 4.1 PRs merged, by era

| Era | Window | Days | PRs merged | Per day |
|---|---|---:|---:|---:|
| Pre-NOSTROMO | 2026-02-09 → 04-19 | 70 | 213 | 3.0 |
| v1 — observer only | 2026-04-20 → 05-10 | 21 | 705 | 33.6 |
| v2 — orchestrator | 2026-05-11 → 09-05 | 118 | 5,182 | 43.9 |
| **v1 + v2 combined** | **2026-04-20 → 09-05** | **139** | **5,887** | **42.4** |

Merge rate 98.8%. Bot-authored: 12 PRs, 0.2%. First-party source added across the era: 1,992,520
lines, against 398,554 in the whole period before it.

### 4.2 Rate and volume

Read as a rate, the era gap is **13.9×**, and it does not survive scrutiny: the weekly series shows a
smooth six-week ramp beginning 2026-04-06 — two weeks *before* v1 existed — compounding at ~1.9× per
week from 12 to 419 PRs/week, with neither v1's nor v2's arrival producing a visible discontinuity in
the growth rate. v2 arrives as the ramp tops out and holds the plateau for seventeen weeks. Cut the
data at a different week and the multiple ranges from 1.07× to 24.7×. That is the signature of a
slope, not a step, and no throughput claim should be built on it.

The claim that does survive is about **volume**, and it uses this operator's own measured velocity as
the baseline — no external benchmark:

| At the rate demonstrated… | PRs/day | 5,887 PRs would take | Actual |
|---|---:|---:|---:|
| …pre-NOSTROMO, whole period | 3.04 | 1,935 days — **5.3 years** | 139 days |
| …pre-ramp, unassisted solo | 1.71 | 3,434 days — **9.4 years** | 139 days |

ExampleOrg's repository absorbed, in four and a half months, an amount of merged work that the same
person in the same repository was demonstrably producing at a pace that would have needed five to
nine years. That is the sense in which the fleet was load-bearing: not that it made the work quicker,
but that it made this quantity of work reachable at all.

### 4.3 Timing and parallelism

Three independent signatures, all from merge timestamps in the operator's own wall-clock timezone.

**Time of day.** Before NOSTROMO the commit clock looks like a person: busiest hour to quietest
runs **22:1**, one hour of the day never merged a single PR in the entire period, and 6.6% of merges
landed between midnight and 07:00. Across the NOSTROMO era that signature is gone — peak to trough
is **3.2:1**, the quietest hour of the day still carries 112 merges, and **19.1%** of all merges land
between midnight and 07:00.

**Continuous operation.** 62 of 128 active days merged work in all four six-hour blocks —
round the clock. The longest unbroken stretch is **30 consecutive hours**, every hour of it merging
at least one PR, 242 PRs total, from 2026-07-28 00:00 to 07-29 05:00.

**Parallelism.** 631 PRs — 10.8% — merged within **60 seconds** of the previous one; 37%
within five minutes. The busiest single hour merged **45 PRs across 9 distinct subsystems** at once
(2026-08-24 16:00), among them `ExampleOrg-support-gateway` itself. One person does not author and land
two independent PRs sixty seconds apart, six hundred times.

**Auto-merge lag.** The ship lane uses `gh pr merge --auto`, so merge time could in
principle lag authoring — overnight merges might be daytime work clearing CI. Measured on a 40-PR
sample, the lag is a median of **1.5 minutes**, with 92% under five. Merge time is authoring time.
The night work is night work.

### 4.4 How this was counted, and its limits

Counted twice from sources that do not maintain each other: the GitHub API by `merged_at` (5,887 for
the era) and squash-merge commits on `origin/main` (5,862). They agree within 0.4%; pre-NOSTROMO
cross-checks 213 against 198. Churn figures exclude the checked-in `.flutter-pub-cache/` tree and
generated files — unfiltered, the same query returns 6.9M added lines, almost all vendored cache.

**What this establishes.** That the volume, the round-the-clock distribution and the parallelism of
the work behind ExampleOrg are outside what one person produces unaided, and that at this operator's own
demonstrated solo velocity the same output would have taken years rather than months.

**What it does not.**

- **It does not isolate NOSTROMO from "running a fleet at all."** The baseline is one person without
  a fleet; the comparison is one person with one. NOSTROMO is the supervisor that made the fleet
  survivable unattended, and it is the one that was actually used — but this data cannot show that no
  other supervisor would have served.
- **PRs are not a fixed unit of work.** A lane that merges small squashed PRs raises the count
  without raising the output. The churn figures are given for that reason, and carry the same caveat.
- **Authorship cannot be split.** Workers run on the operator's own credentials, so the author field
  never separates fleet-written from hand-written.
- **Quality is not measured here.** Defect rate, revert rate and rework are not counted.
- **Operator hours were never recorded** — the one quantity that would turn "the fleet shipped this"
  into "the fleet shipped this unattended." Idle minutes recovered, false nudges and controller
  tokens per pass are likewise unmeasured, though all are derivable from the decision logs NOSTROMO
  already writes.

---

## 5. Against the top five

181 tools surveyed, 22 read in depth. These five are the ones that could plausibly run this fleet on
subscriptions, in the order [RESEARCH.md §1.1](RESEARCH.md) itself ranks them: Claude Code's own
fleet surfaces, then **agent-deck** (closest analogue to NOSTROMO's model), **Gas City** (Gas Town's
successor, the largest rules-driven controller), **Omnigent** (the broadest mechanical match) and
**Paperclip** (the biggest managed-agents board).

| | **NOSTROMO** | Claude Code native† | agent-deck | Gas City | Omnigent | Paperclip‡ |
|---|---|---|---|---|---|---|
| **Supervisor** | AI + doctrine, 10-min tick | Human | LLM conductor, 15 min | Rules only, 30 s | Delegating, no tick | Timer / event heartbeats |
| **Worker finishes a step** | Re-tasked from the plan | Waits; stopped after ~1 h | Idle is terminal | Idle-timeout kill + restart | Waits | Takes the next queued issue |
| **Asks "which approach?"** | Decided by doctrine | Human | Escalates by default | Human, via mail | Mirrored to web for a human | Human |
| **Hangs mid-turn** | Hang taxonomy, same pass | Open bug #75037 | Nudge after 10 min | None while alive | Idle detector only | Detection human-terminated |
| **Usage cap reached** | Park, re-kick, failover | Auto-continue, not `--bg` | Manual account switch | Sleeps on the screen | None | Read-only quota + back-off |
| **Plan discipline** | One plan, stops when done | `/goal`, `/loop` | None | Beads work ledger | None | Task board |
| **Self-audit** | Hourly, adversarial | None | None | None | Per-diff review | None |
| **Injection guards** | Four-stage precedence | First-party trust model | Durable pull inbox | None of this class | ALLOW / DENY / ASK | Approvals + budgets |
| **Mechanism** | pty + headless | First-party | pty (tmux) | pty (tmux) | pty + headless | Headless only |
| **Licence · status** | Private, active | Proprietary, GA | MIT · 837★ | MIT · ~1.2k★ | Apache-2.0 · 9.7k★ | MIT · 80k★ |
| **Weeks to parity\*** | — | 14–22 | 10–16 | 12–16 | 11–17 | 15–20 |

\* **Weeks to parity** — the deep-read agents' estimate of engineer-weeks to reach NOSTROMO's
unattended-fleet behaviour starting from that project. An order of magnitude, not a quote.

† **Claude Code native** is proprietary and first-party: the baseline every alternative sits on,
listed here because §1.1 ranks it first among things that could run the fleet.

‡ **Multica** (48.9k★) is Paperclip's twin — identical ratings on all fifteen dimensions, the same
headless mechanism, the same board model — so it is represented here rather than given a duplicate
column. Star counts as rendered on GitHub, 2026-09-04.

### 5.1 Where each one is ahead

The substrate is commoditised and in several places better than NOSTROMO's. These are the pieces
worth copying, named rather than glossed.

- **Claude Code native** — zero maintenance and first-party state; cross-session messaging with a
  real trust model; the official quota signal (`rate_limits.five_hour`) right in the statusline JSON.
- **agent-deck** — reads Claude's prompt-suggestion ghost text from the raw SGR dim attribute, the
  exact ambiguity NOSTROMO's colourless screen reads cannot resolve, and a child→parent inbox that is
  pull-based and durable, so nothing ever auto-Enters into a buffer.
- **Gas City** — deterministic health patrol in code: crash-loop quarantine at five restarts an hour,
  declarative desired state reconciled every 30 s, a Beads work ledger, 16 harnesses. NOSTROMO's
  stuck logic is model judgement in a prompt file.
- **Omnigent** — the broadest mechanical match, and the only project rated full on both pty control
  and headless driving. Sandboxed workers behind an L7 egress proxy, server-side policy, cross-vendor
  adversarial review of every implementer diff.
- **Paperclip** — dollar budgets with warn and hard stop, Postgres state, two-way Slack, worktrees,
  native mobile, and a community two orders of magnitude larger than anything else here.

### 5.2 What the comparison actually shows

Every one of the five is either a better substrate with no brain, or a brain weaker than NOSTROMO's
running on an older mechanism. What none has is the combination: a controller that decides by written
doctrine, refuses to leave a worker idle, stops when the plan is done, and audits itself against that
plan every hour. That layer is about 7.7k lines of prompt-encoded skills; the estimates for porting
it onto the best available substrate run from 6–8 engineer-weeks at the low end to 25–35 at the high
end.

Two caveats stand. **None of this is benchmarked** — no tool in the table has been measured against
any other, here or anywhere, so every cell is a capability claim. And the field leads NOSTROMO on the
one thing that would settle it: **publishing any measurement at all**. Exactly one project in the
survey, no_human, has released an unattended benchmark.

---

## The honest summary

No open-source tool matches the combination. The substrate — pty control, headless drivers, boards,
worktrees, remote viewers — is commoditised and in several cases better than NOSTROMO's. What has no
equal is the supervisor: a controller that decides by written doctrine, refuses to leave a worker
idle, stops when the plan is done, and audits itself against that plan every hour. That layer is
about 7.7k lines of prompt-encoded skills, and the deep-read estimates for porting it onto the best
available substrate run from 6–8 engineer-weeks at the low end to 25–35 at the high end.

The comparison above is about capability, not throughput — no tool in that table has been
benchmarked against any other. What has been counted is the fleet's own output, in §4: 5,887 PRs
merged into sampleproject across the 139 days NOSTROMO has run, round the clock, in parallel, at a
volume that would have taken this operator five to nine years at his own demonstrated solo pace.

That is not a claim that the supervisor made anyone faster. It is the narrower and more useful claim
that the work behind ExampleOrg was not of a size one person produces by hand, and that a supervised
fleet is what made it reachable. NOSTROMO is the supervisor that was actually used. Whether another
could have served as well is untested — but the thing it was built to do, it was doing, every hour of
those 139 days.

*Weyland-Yutani · Building better worlds*
