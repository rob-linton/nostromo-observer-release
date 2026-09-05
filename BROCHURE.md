# NOSTROMO

**An autonomous supervisor for a fleet of Claude Code sessions on one developer box.**
It keeps four or five workers shipping unattended, on your own Claude Max subscriptions.

`Rust + Flutter` · `macOS + Linux` · `Claude Code CLI` · `BYO Max subscription` · `Loopback-only broker`

> Internal tool · Claude Code fleet supervisor · fact sheet 2026-09-04
> Source: [RESEARCH.md](RESEARCH.md). Tests green on that checkout: broker 112, flagbridge 21.
> No performance figures are claimed, because none exist for NOSTROMO or for any tool it was compared with.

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

None of this has been measured. Idle minutes recovered, false nudges, PRs merged per worker-day and
controller tokens per pass are all derivable from the decision logs NOSTROMO already writes. Until
they are, every claim above is a capability claim, not a performance claim.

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

## The honest summary

No open-source tool matches the combination. The substrate — pty control, headless drivers, boards,
worktrees, remote viewers — is commoditised and in several cases better than NOSTROMO's. What has no
equal is the supervisor: a controller that decides by written doctrine, refuses to leave a worker
idle, stops when the plan is done, and audits itself against that plan every hour. That layer is
about 7.7k lines of prompt-encoded skills, and the deep-read estimates for porting it onto the best
available substrate run from 6–8 engineer-weeks at the low end to 25–35 at the high end.

None of it is measured. The comparison above is about capability, not throughput.

*Weyland-Yutani · Building better worlds*
