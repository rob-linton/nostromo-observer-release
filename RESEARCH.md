# RESEARCH.md — NOSTROMO vs. the agent-manager field

**Question asked:** *Compare NOSTROMO with other agent managers. Is there an open-source alternative that can get the same performance?* Follow-ups: verdict, whether v3 uses the Anthropic API, a re-read of v3 after a pull, and a final verdict on the internal-only, subscription-billed basis.

**Research date:** 2026-09-04. **Tree audited:** `source-revision-0328` (initial pass) then `source-revision-0335` after `git pull` (7 Flag Bridge S8 commits). **Method:** repo audit + three multi-agent research workflows (48 agents, ~9.5M subagent tokens, ~4,000 web/GitHub fetches) over 181 candidates, 22 of them deep-read and each adversarially re-verified against primary sources; plus ground-truth probes of the installed Claude Code 2.1.260 binary and green runs of the broker (112 tests) and flagbridge (21 tests) suites on this checkout. Details in Appendix B.

**How to read this file.** Part 1 is the standing verdict. Part 2 is the comparison report as first written (kept intact, with one superseded section marked). Part 3 is what the pull changed. Part 4 is the borrow list. Part 5 is the corrections log, including what the first pass got wrong. Appendices hold the probes, method, the full candidate index, the deep-read matrix and digests, the completeness critic's report, and sources.

---

## Part 1 — Verdict (internal only, Max-subscription billing stays)

**For an internal fleet of four or five Claude Code workers per box on Max subscriptions, nothing researched replaces NOSTROMO v3 as it stands without giving up capability in use.** Every alternative is either a better substrate with no brain, or a brain weaker than NOSTROMO's running on an older mechanism. The right posture: keep it, stop treating the substrate as the problem (v3 already moved workers off the pty), borrow four or five specific pieces from the field, and start measuring. The one thing the field does that NOSTROMO does not is publish any measurement at all, and even there only one tiny project (no_human) does.

### 1.1 Head to head, against the options that could plausibly run the fleet on subscriptions

| Option | Could it run the fleet today? | What would be lost | What would be gained |
|---|---|---|---|
| Claude Code native (`--bg`, `agents --json`, SendMessage, agent teams) | Partly. Sessions yes, supervisor no. | The never-idle loop, picker adjudication, plan discipline, quota governance. Background sessions are excluded from auto-continue at cap reset; anthropics/claude-code #75037 (sessions dying ~10 min after activity, crash-loop on attach) is open. | Zero maintenance, first-party state, cross-session messaging with a real trust model. |
| agent-deck | Yes, at lower autonomy. | The hang taxonomy and same-tick recovery. Its LLM conductor wakes every 15 min, treats idle as terminal, escalates design pickers by default; account switching is manual; interactive tmux, so it reintroduces the pty class v3 just left. | Durable child→parent inbox, SGR-dim ghost-text detection, cost hard-stops, single MIT binary. |
| Gas City (Gas Town is frozen since 2026-07-23) | Yes for large fleets, no for supervision. | Everything in D3/D4: it is a 30 s rules reconciler (idle-timeout kill, restart, quarantine); no adjudication, questions go to the human. P1 breakages the week of research; Claude Code 2.1.259 broke its nudge (#5954). | Beads work ledger, crash-loop quarantine, declarative desired state, 16 harnesses. |
| Omnigent | As a substrate, yes. | The supervisor tick, doctrine, quota failover — the brain would be ported onto it. | Sandboxed workers with an egress proxy, server-side ALLOW/DENY/ASK policy, cross-vendor adversarial review, multi-user. Mostly things one operator does not need. |
| Paperclip / Multica | Yes, as a task board. | Autonomous stuck recovery (Paperclip made silent-run detection human-terminated on 2026-08-31; Multica watchdogs default to 2 h), picker doctrine, failover. | Dollar budgets, Postgres state, two-way Slack, large communities. Same headless `-p` mechanism v3 now runs. |
| herdr, CAO, AO, Paseo, Orca, Harness Remote | Substrate only, human-driven. | The brain entirely. | Little, now: their advantage was pty ownership, and v3 moved workers off the pty. |

### 1.2 Where NOSTROMO leads the field (internal lens)

- **Autonomy.** A 10-minute tick with a hang taxonomy that acts, doctrine for answering pickers, one-plan discipline with stop-when-complete, an hourly adversarial audit. No open-source project has the combination. The two that tried an AI-supervises-AI chain either degraded (Gas Town, per its author) or hold the AI to observe-only (NOSTROMO's own Flag XO, which is the right design).
- **Quota governance.** Per-account 5h/weekly windows, reset countdowns, and failover proven against headless workers by the C4 test. Only claude-swap matches the failover mechanics; nobody couples it to a supervisor.
- **Guards.** Controller-role refusal, paused, user-active window, ready gate, all server-side. The field has HITL primitives; nobody has this precedence.
- **Fleet tier.** Flag Bridge is unique: nothing surveyed aggregates several harnesses with pinned TLS, pairing codes, a leased observe-only fleet AI and refused-by-default verbs.
- **Mechanism.** With headless workers default-on, NOSTROMO is at parity with the best headless boards, not behind them.

### 1.3 Where the field is ahead, and worth copying

1. **Hard-bounded stuck detection in code.** no_human's StuckDetector (same tool+input ×9 aborts, same error ×2 warns, A-B-A-B ping-pong) and Gas City's crash-loop quarantine are deterministic; NOSTROMO's busy-stuck and drifting logic is model judgment in `tick.md`. The headless event stream already carries what is needed to compute these in the broker's `headless_state`.
2. **Spend governance as code.** Paperclip, agent-deck and Omnigent have per-agent budgets with warn and hard-stop. NOSTROMO's is quota-window based only.
3. **Quota signal hygiene.** claude-swap measured the undocumented usage endpoint locking accounts out at ~28–30 requests/hour and built adaptive polling around it; Claude Code now exposes `rate_limits.five_hour` / `seven_day` in the statusline JSON officially. Read the official signal first, fall back to the endpoint.
4. **Durable child→parent signalling.** agent-deck's per-parent inbox with dedup and dead-letter is pull-based, so nothing ever auto-Enters into a buffer.
5. **Measurement.** Idle minutes recovered, false nudges, PRs merged per worker-day, controller tokens per tick — all derivable from the existing JSONL decision logs, and the v3 plan's Phase-2 parity gate needs them anyway.

### 1.4 Two standing risks that internal-only does not remove

- **The subscription terms.** Running N unmodified `claude` binaries under one's own login is inside the sanctioned envelope. The multi-account hot-swap is what the legal page's "collect, store, or intermediate Claude.ai credentials" clause reads against, and enforcement is server-side and unannounced. Internal use changes who is exposed, not whether. Cheap mitigation: manual-mode failover with the operator in the loop, which is where the AUTO/MANUAL toggle already sits.
- **Bus factor.** Doctrine lives in a 164 KB CLAUDE.md that only one person edits safely. Move the deterministic parts into code, split the rest into skill files, let tests carry the invariants.

---

## Part 2 — The comparison report (2026-09-04)

*Research date: 2026-09-04. Written against commit source-revision-0328 before the pull to source-revision-0335; Part 3 records what the pull changed. Method: repo audit of this checkout + three multi-agent research workflows (48 agents, ~9.5M tokens, ~4,000 web/GitHub fetches), every deep-read adversarially re-verified against primary sources. Egress caveats at the end.*

### 2.1 Verdict

**No open-source project reproduces NOSTROMO as a whole, and none publishes the kind of performance evidence that would let anyone claim "the same performance". NOSTROMO does not publish any either.** The comparison therefore has to be made on mechanism and capability coverage, not on numbers.

On that basis the field splits cleanly:

- **The substrate NOSTROMO built (pty ownership, screen reads, keystroke injection, guards, headless drivers, remote viewer) is now commoditised and, in places, done better in open source** — herdr (Apache-2.0, 35k★), awslabs/cli-agent-orchestrator (Apache-2.0), Untrivial's Agent Orchestrator (Apache-2.0), Paseo (Apache-2.0) — and Anthropic ships a structured first-party version of it in Claude Code 2.1.260 (`--bg`, `claude agents --json`, attach/logs/respawn, cross-session SendMessage, Remote Control).
- **The "brain" — an LLM controller that reads every worker every 10 minutes, classifies hangs, answers pickers by doctrine, and never lets a pane idle — has no open-source equal at NOSTROMO's depth.** The nearest are agent-deck's LLM "conductor" on a 15-minute heartbeat (MIT, 837★, one maintainer; escalates design pickers by default), Gas Town's Witness/Deacon patrol (MIT, frozen since 2026-07-23; its successor Gas City keeps only a rules reconciler), Omnigent's Polly orchestrator (Apache-2.0, 9.7k★; no supervisor tick), repomon's repomind (Apache-2.0, 17★; refuses decision-class questions by design), amux's rules watchdog, and oh-my-claudecode's leader rules (in-session only).
- **Quota governance with multi-account failover exists in open source** (claude-swap auto-rotation, Gas Town `gt account` + quota_dog, agent-deck switch-account, proxy-style cc-switch / teamclaude / claude-rotate) — so the v3 plan's "nothing ships it" is wrong — **but the whole cluster, NOSTROMO's hot-swap included, sits in a ToS grey zone** that Anthropic's legal page has tightened twice in 2026.

**Practical answer:** if you want NOSTROMO-class unattended throughput from open source today, you assemble it: an OSS substrate (herdr, Omnigent or CAO for interactive panes; Paseo, Paperclip or native `--bg` for headless; agent-deck if you want a conductor skeleton too) plus a port of NOSTROMO's own `/tick` doctrine, which is ~7.7k lines of markdown skills and MCP tool calls and is the one genuinely non-commodity part of this repo. The deep-read agents' estimates for reaching parity on top of each substrate range from ~6–8 engineer-weeks (herdr MVP) to 25–35 (Symphony, OMC). Nothing off the shelf gets you there without that work.

### 2.2 What NOSTROMO actually is (source-grounded)

| Fact | Evidence |
|---|---|
| **Private, not open source.** | GitHub repo `review-maintainer/nostromo-observer` is private; no LICENSE file anywhere; only `license = "MIT"` fields in 8 Cargo.toml manifests; v3 plan §5.5 sketches Free/Pro/Team tiers. |
| **Size.** | ~28.3k lines Rust (broker 11.7k, flagbridge 6.1k, observerd 4.5k, bridge 2.8k, …), ~12.7k lines Dart (term 9.7k, app 3.0k), **7.7k lines of slash-command skills** (super-tick 1,103, tick 747), ~4.8k shell. |
| **The brain is prompt-encoded.** | Hang taxonomy, DIRECTIVE #1 decision tree, attack-large-work / no-shortcuts / two-strike, picker adjudication all live in CLAUDE.md (164 KB) + `.claude/commands/*.md`, executed by a Claude Code controller session. There is no deterministic classifier; `/test-tick` is a fixture smoke test. |
| **Coverage of the 15 dimensions.** | 11 shipped, 4 partial: D5 git-push "pull now" broadcast is specified in CLAUDE.md but has no tick.md step; D12 build-concurrency/OOM caps are doctrine only; D14 slots carry cwd+label only (no per-slot ports/DB — see the ‡ note under the matrix: re-rated F on the bar the peers were held to); D15 prompt-suggestion disable and model routing are manual doctrine. |
| **Performance is not benchmarked.** | Zero measured throughput/utilisation/cost numbers in README, RUNSHEET, PLANS, reports/. Only anecdotes in doctrine (4–5 workers, 10-min tick, ~20-min busy_stuck, a 5h cap burned in ~20 min by a startup fan-out). The v3 plan's Phase-2 "both-halves parity gate" would be the first real measurement. |
| **Admitted failure modes.** | Prompt-suggestion "phantom prompts" (once a real GO for a paid AWS run), buffered-text provenance unsolvable from a colourless screen, wedged term WebSockets needing an operator restart, controller context overflow, fleet-wide rate-limit storms from >2 simultaneous turn-starts, OOM reaping the controller, 205 GB of target/ filling the disk, CLAUDE.md over the size limit. The v3 plan itself calls pty scraping "the worst available mechanism". |

### 2.3 How "performance" was judged

No candidate — commercial or open source — publishes fleet-supervision throughput. What exists is vendor marketing: Symphony "landed PRs +500% in three weeks" (OpenAI, unverifiable), Gas Town self-reports on its own repo, Untrivial "30 concurrent agents at peak", herdr "95% less CPU with ten agents", OMC "3–5× faster" (own claim). So "same performance" is assessed as: **can it keep N Claude Code workers productively shipping unattended, recover the same hang classes within minutes, coordinate clones on one remote, stay inside quota, and let the operator steer from Slack/phone?** — i.e. coverage of the 15 dimensions below plus who the supervisor is.

Dimensions: D1 pty control of interactive TUIs · D2 headless stream-json driver · D3 autonomous hang-taxonomy loop · D4 doctrine-driven picker adjudication · D5 cross-clone git coordination · D6 plan-driven operation + fleet memory · D7 hourly adversarial plan audit · D8 quota tracking + multi-account failover · D9 server-side injection guards + human hand-off · D10 two-way Slack / remote viewer / fleet console · D11 hook-fed observability UI · D12 box-resource governance · D13 local-first self-hosted, BYO subscription · D14 multi-repo slots / parallel instances · D15 remote session settings (effort/model/renderer).

### 2.4 Capability matrix (F = full & autonomous, P = partial or human-in-loop, – = absent)

| Project | Licence | Status (2026-09-04) | Supervisor | D1 | D2 | D3 | D4 | D5 | D6 | D7 | D8 | D9 | D10 | D11 | D12 | D13 | D14 | D15 | Weeks to NOSTROMO parity* |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| **NOSTROMO** | private | active | ai+rules | F | F | F | F | P | F | F | F | F | F | F | P | F | F‡ | P | — |
| Claude Code 2.1.260 first-party (`--bg`, agent view, teams, SendMessage, Remote Control) | proprietary | GA core; fleet surfaces preview/experimental | human | P | P | P | – | P | P | P | P | P | P | P | – | P | P | P | 14–22 |
| herdr | Apache-2.0 (was AGPL until 2026-08-03) | active, 35.3k★ | human | F | – | P | – | P | – | – | P | P | P | P | – | P | F | P | 14–20 (MVP 6–8) |
| Gas Town | MIT | **frozen since 2026-07-23**, 17.9k★, superseded by Gas City | ai+rules | P | P | P | P | F | F | P | P | P | P | F | P | P | F | P | 10–16 |
| amux | MIT + Commons Clause (not OSI) | active, 383★, 1 maintainer | rules | F | – | P | P | P | P | P | P | P | P | F | P | F | P | P | 10–14 |
| awslabs/cli-agent-orchestrator (CAO) | Apache-2.0 | active, ~1.2k★ | ai (supervisor session, no loop) | F | – | P | – | P | P | P | – | P | P | P | – | P | P | P | 14–22 |
| Untrivial Agent Orchestrator (AO) | Apache-2.0 | active, 10.9k★ | rules | P | F | P | – | P | P | P | P | P | P | P | P | P | F | P | 16–24 |
| Paperclip | MIT | active, 80k★ | ai+rules | – | F | P | – | P | F | P | P | P | F | F | P | F | F | P | 15–20 |
| Multica | "Multica License" (Apache + restrictions; not OSI) | active, 48.9k★ | rules | – | F | P | – | P | F | P | P | P | F | F | P | F | F | P | 14–18 |
| repomon + repomind | Apache-2.0 | active, 17★, bus factor 1 | ai+rules | F | – | P | – | P | P | P | P | P | P | P | P | F | F | P | 12–18 |
| oh-my-claudecode (OMC) | MIT | active, 39k★ | ai+rules (in-session) | P | – | P | P | P | P | P | P | P | P | P | – | P | P | P | 25–35 |
| Paseo | Apache-2.0 | active, 16k★ | human | P | F | P | – | P | P | – | P | P | F | P | – | F | F | P | 8–14 (10–18 with pty) |
| OpenAI Symphony | Apache-2.0 | preview, Codex-only, 27k★ | rules | – | P | P | – | – | P | – | P | – | P | P | – | P | P | P | 25–35 |
| Claude Code Agent Farm | MIT + OpenAI/Anthropic rider (not OSI) | maintenance-only, 916★ | rules | P | – | P | – | P | P | – | – | – | – | P | – | P | P | – | 20–30 |
| claude-swap (+teamclaude, Claudexor) | MIT | active, 2.3k★ | rules | – | – | P | – | – | – | – | **F** | – | – | P | – | P | P | – | 22–30 |
| Harness Remote (+Happy) | Apache-2.0 | active, 326★ | human | – | P | – | – | – | – | – | – | P | P | P | – | P | P | P | 26–34 |
| agent-deck | MIT | active, 837★, 1 maintainer | ai+rules (LLM conductor, 15-min heartbeat) | P | – | P | P | P | P | – | P | P | F | P | P | F | F | P | 10–16 |
| Gas City (Gas Town successor) | MIT | active, ~1.2k★, 703 open issues | rules (30 s reconciler) | P | P | P | – | P | P | P | P | P | F | P | P | F | F | P | 12–16 |
| Omnigent (Databricks-originated) | Apache-2.0 | active, 9.7k★, breaking releases | ai+rules | F | F | P | P | P | P | P | P | P | F | P | P | F | F | P | 11–17 |
| Orca (Stably AI) + cmux, Superset | MIT | active, 61.6k★, daily releases | human (opt-in agent control plane) | F | P | P | – | P | P | – | P | P | F | P | P | F | F | P | 12–18 |
| no_human | MIT (+trademark) | active, 257★, solo author | ai+rules (headless task factory) | – | F | P | P | – | P | P | P | – | P | P | – | P | P | P | 14–18 |
| cc-switch (+sub2api, CLIProxyAPI) | MIT | active, 131k★ | none (config/proxy switcher) | – | – | – | – | – | – | – | P | – | – | P | – | P | – | P | 25–35 |

\*Deep-read agents' engineer-week estimates to reach NOSTROMO's unattended-fleet behaviour starting from that project; treat as order-of-magnitude.

‡ D14 re-rated P → F on 2026-09-05 (operator correction). The first pass held NOSTROMO to a stricter bar than the peers: it scored P because the per-slot port/DB registry (v3 plan §4.1) is still plan, while every peer rated F was scored on multi-repo slots + parallel instances alone. On that bar NOSTROMO is F: slots are any absolute cwd (`broker/src/slots.rs`), `setup.sh` tags ports per login so several stacks run on one host, the `/tick` collision check is keyed on `git_remote_url`, and Flag Bridge aggregates several fleets each on its own host and repos (`flagbridge/src/fleet.rs`). Only the per-slot dev-stack registry remains planned.


### 2.5 Profiles of the closest peers (verified)

**herdr** — YC-backed Rust "tmux for agents": a background server owns every PTY, classifies each pane idle/working/blocked/done/unknown from a remotely-updated screen manifest, exposes NDJSON JSON-RPC over a Unix socket (`pane.read`, `agent.prompt` which refuses a blocked agent, `agent.send_keys esc|enter|ctrl+c|shift+tab`, `events.subscribe`), survives reboot, SSH thin client, 500+ plugins. **No supervisor in core**; the official skill tells an LLM controller to "ask the user before answering" a blocked UI. Ecosystem autonomy is thin scripts (herdr-nudge: wait idle → send "continue"). Open bug #3587: `agent start --kind claude` never reaches ready on Linux. Verdict: the best open substrate for NOSTROMO's D1, no brain.

**Gas Town** — Steve Yegge's Go/tmux/Beads "town" of 20–50 interactive Claude Code sessions with a Mayor, Witness (per-rig AI patrol), Deacon (cross-rig AI patrol), Dogs (stuck-agent-dog, quota_dog, reaper), Refinery merge queue, built-in `gt account` multi-account switching. Closest architectural analogue to NOSTROMO's AI-supervises-AI model. But: hung-session/GUPP thresholds are 30 min vs NOSTROMO's ~6-min three-stage handler; Witness only nudges or escalates, never answers pickers; no control-key API; no two-way Slack. **Frozen since 2026-07-23**, 345 open issues, no release since June; Yegge's August essay says it "fell apart at the seams" and the official direction is Gas City (see §5b).

**amux** — single-maintainer Rust control plane (MIT + Commons Clause, so not OSI open source): tmux panes, SQLite board with compare-and-swap claims, Claude Code hooks for self-reported status, per-turn cost ledger, native iOS/PWA/Telegram. Rules-only supervision: auto-answers exactly two Claude prompts (rate-limit menu → "stop and wait", context-full → compact), pauses background work when the single account's 5h/weekly window is exhausted, marks crashed sessions "interrupted" without respawn. No LLM in the loop.

**awslabs/cli-agent-orchestrator (CAO)** — Python/FastAPI/SQLite; spawns 12 provider CLIs in tmux (or herdr), infers IDLE/PROCESSING/COMPLETED/WAITING_USER_ANSWER/ERROR from capture-pane regexes or FIFO events, gives a *supervisor session* MCP tools (assign/handoff/message/inbox, worktree isolation, scheduled flows). Handoff polls every 1 s with a 600 s timeout. No periodic loop, no hang taxonomy beyond the five states, no picker answering, no quota, no Slack two-way. Verified from source.

**Untrivial Agent Orchestrator (AO)** — Go daemon + Electron/Expo "Agent IDE", 26 harnesses, hook-derived activity states, SQLite CDC, full PR/CI/review loop the daemon runs without a human (merge-conflict nudges *do* paste into a needs-input session). The LLM orchestrator is explicitly "human-facing"; idle/blocked sessions get a Kanban "Needs you" column, no nudge. Multi-account + OAuth usage tracking is an open PR (#4813), not on main.

**Paperclip** (80k★) and **Multica** (48.9k★) — the two big "managed agents" boards. Both drive Claude Code **headless only** (`--print --output-format stream-json`; Multica hardcodes `--disallowedTools AskUserQuestion`), both have Postgres state, budgets/approvals, two-way Slack, worktrees, native mobile. Paperclip's agents run as timer/event heartbeats; since v2026.831.0 its silent-run detection "no longer takes action on its own" (human-terminated). Multica's watchdogs default to 2 h. Multica's licence adds hosting/competition restrictions (not OSI).

**repomon + repomind** — the most NOSTROMO-shaped architecture in the wild: Rust daemon + tmux lanes + a Claude "repomind" session acting over MCP with server-enforced autonomy levels and a 100-actions/session cap, fixture-tested permission-dialog rules engine, Windows ConPTY host, Tauri desktop. Deliberately **refuses decision-class questions** (`approve_agent` errors), supervision disabled by default, 17★, one author, 846 commits in 13 weeks.

**oh-my-claudecode (OMC)** — 39k★ Claude Code plugin. Its `/team` runs teammates inside one session (native Agent Teams); `omc team` spawns real interactive `claude --dangerously-skip-permissions` panes in tmux with a 30 s idle-nudge (max 3) — but only while an `omc_run_team_wait` MCP call is polling. Watchdog rules ("5 min silent → status check, 10 min → reassign") are prompt instructions executed by the leader model. High churn (v5.0 removed 17 legacy commands), no quota failover, no remote.

**Paseo** and **Harness Remote** — multi-harness remote control planes (Paseo: Node daemon + iOS/Android/web/Electron, drives Claude Code via the Agent SDK; Harness Remote: per-machine Node daemon over ACP with Android/PWA). Both are human-steered; neither supervises. Paseo is the cheapest base for a *headless* NOSTROMO-style fleet (typed turn events, permission resolution, Hub dispatch from Slack/GitHub/Linear).

**OpenAI Symphony** — Apache-2.0 spec + Elixir reference: issue tracker as control plane, per-issue workspaces, OTP supervision, but Codex app-server protocol only (a Claude shim would be net-new), in-memory state, "low-key engineering preview". Blocked issues wait for a human.

**claude-swap** — the reference OSS implementation of NOSTROMO's D8: polls the same undocumented OAuth usage endpoint, hot-swaps `~/.claude/.credentials.json` + `~/.claude.json` under Claude Code's own mkdir locks (including the 2.1.218+ `.oauth_refresh.lock`), autoswitch at 90 % with cooldown/hysteresis, adaptive polling because the endpoint locks accounts out after ~28–30 requests/hour. Battle-tested where NOSTROMO's auto-swap is still gated MANUAL. No ToS disclaimer.

### 2.5b Supervisor-class projects the completeness critic found missing

**agent-deck** — the closest open-source analogue to NOSTROMO's *model*: a Go/tmux session manager whose supervisor is an LLM "conductor" (an ordinary Claude/Codex/Hermes session) woken every 15 minutes by a systemd/launchd heartbeat to "check sessions in your group, auto-respond where safe, and report what needs my attention". Status is hook-driven (7 Claude Code hooks per config_dir) with pane-sniffing fallback; children report to a durable per-parent inbox (dedup, dead-letter) drained at the conductor's Stop hook; a Python watchdog nudges `waiting` children after 10 min of unchanged pane hash and restarts critical sessions; per-profile `CLAUDE_CONFIG_DIR` accounts with a credential keep-warm daemon; two-way Telegram/Slack/Discord; cost budgets with hard stops. Two things it does *better* than NOSTROMO: it detects Claude's prompt-suggestion ghost text from the raw SGR dim attribute (the exact ambiguity NOSTROMO's colourless screen reads cannot resolve), and its child→parent bus is pull-based and durable. Where it stops short: idle is a terminal state (no never-idle dispatch from a plan), POLICY.md *escalates* design decisions and "which approach?" pickers by default (the inverse of attack-large-work), no context-full/rate-limit actions, `switch-account` is manual, no plan-fidelity audit. Verified from source; last commit 2026-08-24, single maintainer "looking for co-maintainers".

**Gas City** — what Gas Town's machinery was extracted into (MIT, ~1.2k★, 8 commits on 2026-09-04). A declarative `city.toml` of agents/rigs/formulas/orders reconciled by a Go controller every 30 s (start missing, stop orphans, restart config-drifted, adopt live sessions), Erlang-style health patrol (`idle_timeout` kill+restart, crash-loop quarantine at 5 restarts/hour), Beads/Dolt work ledger, 16 harnesses, typed OpenAPI control plane, web dashboard. Supervision is **rules only**: no stall detection for alive-but-stuck sessions, no adjudicator (questions go to the human via mail), quota limited to transcript cost reporting and rate-limit-screen sleep (multi-account issue #19 open since March). Churning hard: 753 commits since the last tag, a burst of P1 "core workflow broken" issues 2026-09-01..03, and Claude Code 2.1.259 broke its nudge submit (#5954). Yegge himself wrote on 2026-08-04 that Gas Town "effectively burned down".

**Omnigent** — Databricks-originated Apache-2.0 "meta-harness" (9.7k★): server + runner + web/desktop/iOS + CLI over 13 agents. Drives Claude Code both ways — `claude-native` wraps the real TUI in a private tmux server (send-keys, capture-pane every 1 s, an idle detector on 10 s unchanged screen or dialog markers, optional bwrap/seatbelt sandbox + L7 egress proxy) and `claude-sdk` headless — and installs hooks that POST to the server for ALLOW/DENY/ASK policy and AskUserQuestion mirroring to the web. "Polly" is a delegating orchestrator with cross-vendor adversarial review of every implementer diff. It is the broadest mechanical match to NOSTROMO (the only project rated full on both D1 and D2), but there is no periodic supervisor tick, no hang taxonomy, no doctrine adjudication, no multi-account quota governance; 12 minor releases in 11 weeks with breaking changes.

**Orca** (61.6k★, MIT, Stably AI) with **cmux** and **Superset** — the category's biggest project is a human-driven Electron "Agent Development Environment": Orca-owned node-pty per agent, managed hook installers for 8 agents, Needs-You/Working/Done/Idle dashboard, worktree per agent, native iOS/Android, Windows support, manual account hot-swap with 5h/weekly meters. An opt-in `orca terminal read|send|wait --for tui-idle` CLI lets an agent drive panes, but the dispatch/stall path carries a chain of open P0 bugs (#13488, #16095, #17066, #18368). No autonomous supervisor.

**no_human** — a solo-author (257★) headless "ticket → reviewed PR" factory on the Claude Agent SDK with hard bounds (StuckDetector: same error ×2 advisory, same tool+input ×9 abort), tamper guard on test counts, an adversarial fresh-context reviewer told to "refute done", an eight-category blocker taxonomy, and the only self-published unattended benchmark in the whole field (2026-07-21: 25/53 tickets satisfied unattended). Orthogonal to NOSTROMO's pty model; no interactive sessions, no Slack two-way, single-account by design.

**cc-switch** (131k★, MIT) — despite the star count, it switches **API providers**, not subscription accounts: it writes `ANTHROPIC_API_KEY`/`ANTHROPIC_BASE_URL` into settings.json (hot-reloaded) or routes through a local proxy with a documented circuit breaker; the open issue #4850 confirms multiple "Claude Official" cards do not actually switch OAuth accounts. sub2api (LGPL, 40k★) pools subscription accounts behind an API and warns it "may violate the terms of service of Anthropic". Neither tracks Max 5h/weekly windows the way claude-swap or NOSTROMO's usage.rs do.

### 2.6 The first-party baseline (Claude Code 2.1.260, verified against the installed binary and docs)

Confirmed from the binary in this container: `claude --bg` starts a daemon-managed background session; `claude agents --json` lists sessions with `status: idle` / `state: done` for background sessions (interactive sessions expose only pid/cwd/kind/sessionId); `attach`, `logs`, `stop`, `rm`, `respawn`; `--remote-control`; `--cloud`; `-p --input-format stream-json --output-format stream-json --include-hook-events`; `--permission-prompts host|none`; `--max-budget-usd`; `--prompt-suggestions false`. Verified from docs/CHANGELOG by the research agents: cross-session `SendMessage`/`ListAgents` over per-user Unix sockets (a message to an idle session starts a turn; "never counts as your consent"); Agent Teams behind `CLAUDE_CODE_EXPERIMENTAL_AGENT_TEAMS=1` with `TeammateIdle` exit-2 as a native keep-working lever (one team per session, no nesting, unavailable in `-p`); auto-continue at usage-limit reset (default on since 2.1.234, not for `--bg`/`-p`); `/loop`, `/goal`, dynamic workflows; statusline JSON `rate_limits.five_hour|seven_day.used_percentage` + `resets_at` as an *official* quota signal; Channels for Telegram/Discord/iMessage (Slack is not an official channel).

What is **not** there: any first-party unattended fleet supervisor (agent view stops a finished, unattached session after ~1 h — the opposite of never-idle), doctrine-based picker answering, cross-clone collision detection, multi-account anything, byte-level TUI control for third parties. Reliability caveat for the v3 plan's Phase 0: issue #75037 (open since 2026-07-06) reports background sessions stopping ~10 min after the last interaction and crash-looping on attach.

Corrections to this repo's own doctrine surfaced along the way: (1) `--effort ultracode` **is accepted** as a launch flag since 2.1.203 (confirmed here: `--effort bogus` warns, `--effort ultracode` does not), so the term's three-attempt `/effort ultracode` inject can become a flag; the persisted setting/env var reportedly still don't take it. (2) `agents --json` exposes structured state only for background sessions. (3) The v3 plan's "the only commercial peer offering self-hosted workers is Warp Oz" is out of date — Cursor self-hosted cloud agents, Anthropic self-hosted environments, Copilot on ARC runners and Managed Agents self-hosted sandboxes all exist.

### 2.7 Terms of service — the constraint every alternative shares

From `code.claude.com/docs/en/legal-and-compliance` (live 2026-09-04): OAuth login is "intended exclusively for purchasers of … subscription plans … to support ordinary use of Claude Code and other native Anthropic applications"; "Advertised usage limits for Pro and Max plans assume ordinary, individual usage"; developers "may not collect, store, or intermediate Claude.ai credentials or session tokens"; nothing "prevent[s] an end user from signing in to the unmodified Claude Code binary with their own Claude subscription". The section was added ~2026-02-18 (stricter wording) and softened 2026-04-04, when third-party harnesses were moved to "extra usage" billing. Two GitHub issues asking whether a subscriber automating the official CLI counts as a third-party harness (#43556, #56250) were closed "not planned" with no Anthropic reply.

Consequences: running N unmodified `claude` binaries under one subscription is on firm ground; a broker that reads/writes several accounts' credential files (NOSTROMO's failover, claude-swap, cc-switch-style rotation, Gas Town quota_dog) is the exposed part. The sanctioned overflow path is usage credits, not a second account.

### 2.8 Recommendations (as first written — superseded)

> The five recommendations originally written here assumed workers still ran in pty panes. The pull to source-revision-0335 showed Phase C headless workers are default-on, which retires recommendations 1–3 (retire the plumbing, adopt herdr, port `/tick` to structured levers) as already done or moot. The standing recommendations are in **Part 4**. Kept for the record:
>
> 1. Keep the brain, retire the plumbing. 2. Consider herdr (or CAO on herdr) as the interactive-pane substrate. 3. Port `/tick` doctrine to structured levers. 4. Treat multi-account failover as a personal-mode feature with a ToS warning and read usage from the official statusline fields. 5. Licensing considerations for a product (not applicable — internal only).

### 2.9 Method and caveats

- Three workflows: 6-lane survey (7 agents, 181 candidates), 15 deep-reads each followed by an adversarial verifier + completeness critic (33 agents), 6-candidate gap-fill with 2 verifiers (8 agents). Verifiers confirmed most load-bearing claims; corrections were mostly scope/precision (noted in profiles). The one refuted claim was the ToS agent's "no February-2026 change" — the docs mirror shows the section landed 2026-02-18.
- The sandbox egress proxy blocked most vendor domains (Anthropic docs and GitHub were reachable); commercial-product facts (Devin, Cursor, Warp Oz, Jules) rest on search snippets and are low/medium confidence and not load-bearing here. GitHub API was blocked; star counts are as rendered on repo pages on 2026-09-04.
- NOSTROMO itself was audited from this checkout (50 squashed commits, all dated 2026-09-04); runtime artefacts (reports/, logs/) are empty here, so "no performance data" means none committed to the repo.


---

## Part 3 — NOSTROMO v3 as built (tree at `source-revision-0335`, after `git pull`)

### 3.1 What the pull brought

Seven commits, all Flag Bridge S8: the Flag XO headless driver (S8.3), its runtime home templates + installer (S8.2), the rmcp `/mcp` transport serving the twelve `FlagBridgeTools` behind a bearer guard, Slack delivery for `post_flag`/`post_bus`, `read_channel`/`read_bus` from the console's Slack app, the fleet lease published and read back on `#nostromo-bus`, per-ship `failed_polls` DARK classification, and the G-8 integration test. 22 files, +2,748/−81.

### 3.2 What "v3" is in the code

- **Workers are headless Claude Code processes by default, not pty panes.** `term/lib/main.dart:178`: "Model A (Phase C): worker headless mode … **Default ON** (Phase C complete + verified 2026-09-04 — spawn/kill/render/drive/model+effort inheritance/categorization all proven; C4 account_uuid swap PASSED). Opt OUT with `OBSERVER_TERM_HEADLESS=0`". Each slot spawns `claude -p --input-format stream-json --output-format stream-json --verbose --effort xhigh [--model <inherited>] --dangerously-skip-permissions` (`term/lib/src/headless_worker.dart:250`); the term ships the NDJSON to the broker, renders a transcript view, and the broker derives `headless_state` (starting/working/idle/error) that `/tick` categorizes from instead of screen tells (`tick.md:429-437`). The controller is the only pty left.
- **Slot registry + on-demand spawn.** `broker/src/slots.rs` (identity = absolute cwd, `slots.json`), `broker/src/spawn.rs` (`spawn_worker_impl`: slot membership, duplicate refusal, launch via the resident controller term, audit row), MCP tools `list_slots` / `spawn_worker` / `stop_worker`.
- **Model inheritance.** `broker/src/model_relay.rs` scrapes the controller's live model from its status line and pushes `SetModel` to workers when it changes; effort is always ultracode via a `/effort ultracode` first turn (comment: "VERIFY live").
- **Flag Bridge S1–S8.** A fleet console dialling each harness over WireGuard with pinned TLS and Docking Codes, plus the **Flag XO**: a second-tier headless Claude session driven by `flagbridge/src/flagxo/driver.rs` (`/fleet-tick` every 30 min, `/fleet-review` every 4 h, no `/loop`, skip-if-running with alert after two skips, respawn on context overflow with a `[recovery]` kickstarter, shed on host pressure, 5-min fleet lease renewed at TTL/2). Twelve read-only MCP tools; `verb()` refuses `fleet-gate-not-passed` unconditionally in tier (i). Its CLAUDE.md drops DIRECTIVE #1 on purpose: it never keeps a Ship busy and never types into one.

### 3.3 Does v3 use the Anthropic API? No.

Every worker and the Flag XO run the stock `claude` binary in headless mode. `term/lib/src/env.dart:54` ("Auth/billing guard (Phase C)") strips `ANTHROPIC_API_KEY`, `ANTHROPIC_AUTH_TOKEN` and `CLAUDE_CODE_OAUTH_TOKEN` from every pane's environment so all panes bill to the Max subscription from `~/.claude/.credentials.json` and remain failover-swappable; `term/test/env_allowlist_test.dart` pins this as a "billing-safety invariant". The only Anthropic endpoints called directly are the OAuth usage/profile URLs in `broker/src/usage.rs`. The operator confirmed (2026-09-04) that API billing is not planned. Consequence for the comparison: the ToS position is unchanged (subscription; the exposed part is the multi-account swap), the 5h/weekly caps remain the governing constraint, and the failover subsystem remains load-bearing.

### 3.4 Verification on this checkout

| Suite | Result |
|---|---|
| `broker` (`cargo test --locked -j 2`) | 112 passed, 0 failed |
| `flagbridge` (`cargo test --locked -j 2`) | 21 passed, 0 failed, incl. `mcp_transport`, `g8_flag_bridge`, `flag_lease`, `flag_driver_lease`, `flag_posts`, `flag_reads`, `tls_pin` |
| `term` (`flutter test`) | not runnable in the research container (no Flutter) |

### 3.5 Still gated, per the repo's own notes

- Flag XO confinement: `flagxo-home/settings.json` deny lists do **not** bind because `HeadlessSession::spawn` hardcodes `--dangerously-skip-permissions`; the real boundary is the S8.5 `flagxo` unix login (not yet done). The README says so plainly.
- `read_channel` / `read_bus` return well-formed empty results until wired; the driver, not the MCP, resets per-tick counters.
- fleetd, the cockpit, the autoscaler and permission profiles from `PLANS/nostromo-v3-migration-plan.md` are still plan.

### 3.6 How this changed the verdict

1. The first-pass line "best brain, worst body" is now mostly historical. For workers, v3 is mechanically in the same class as Paperclip, Multica, Paseo and no_human: a structured stdin/stdout channel with event-derived state. The phantom-prompt, buffered-text and wedged-term classes are gone for workers by construction.
2. The headless path has its own hang class, already recorded in CLAUDE.md: a headless worker that ends a turn "standing by" for a background task hangs because nothing starts its next turn. Two more to watch: `-p` sessions are excluded from Anthropic's native auto-continue at usage-limit reset, so the cap doctrine stays load-bearing; and bypass-permissions is hardcoded, so there is no permission gating on workers.
3. The Flag Bridge tier is unique in the field (Harness Remote and Happy aggregate machines for a human; Paseo Hub dispatches; none supervises across harnesses).
4. Unchanged: no performance measurement anywhere, single-operator, Claude-only, and the ToS exposure sits exactly where it did.

---

## Part 4 — Standing recommendations (borrow list)

1. **Deterministic stuck/quarantine logic in the broker for headless workers** (from no_human's `core/bounds.py` StuckDetector and Gas City's health patrol): repeated identical tool calls, repeated error signatures, ping-pong edits, frozen event stream ≥ N min, crash-loop quarantine at K restarts per window. Emit them as `headless_state` sub-states so `/tick` spends no tokens noticing them.
2. **Per-slot spend budgets** with warn/hard-stop (Paperclip, agent-deck, Omnigent pattern), derived from the stream-json `result` cost fields the driver already parses.
3. **Official quota signal first.** Read `rate_limits.five_hour|seven_day.used_percentage` + `resets_at` from the statusline JSON; keep the OAuth endpoint as fallback and adopt claude-swap's polling budget (~28–30 req/h/account) in `usage.rs`.
4. **Pull-based durable child→parent inbox** (agent-deck pattern) as the successor to the push bus for headless workers: no auto-Enter, dedup, dead-letter.
5. **Measure.** From `reports/orchestrator/*.jsonl`: idle minutes recovered per worker-day, nudges that produced no turn (false nudges), PRs merged per worker-day, controller tokens per tick. This is also the v3 plan's Phase-2 parity gate.
6. **Keep failover in MANUAL** unless the operator is in the loop; the C4 test proves the mechanism, the terms decide the posture.
7. **Split CLAUDE.md**: deterministic parts into code, the rest into skill files, so a live pane can pick up doctrine changes and the bus factor drops.

---

## Part 5 — Corrections log

What this research got wrong or had to revise, and what it corrected in the repo's own doctrine.

**Revisions to this research's own verdict**
- The first-pass verdict ("best brain, worst body", "mid-migration") overweighted pty scraping. Cause: the audited tree was `source-revision-0328`, seven commits behind, and the Phase C "Default ON … verified 2026-09-04" state was read only after the pull. Corrected in Part 3.
- "The v3 plan is right that this is the product" framed NOSTROMO as a product; the operator clarified it is internal only. Part 1 is written on that basis; the product-framed material in Part 2 §2.8 is marked superseded.
- The API-billing question: the research first offered two branches; the tree and the operator both settle it as subscription billing (Part 3.3).

**Correction to this research's own matrix (2026-09-05)**
- NOSTROMO's D14 was scored P against a stricter bar than the peers (the planned per-slot port/DB registry). On the bar the peers were held to — multi-repo slots and parallel instances per host — it is F: any-cwd slots, per-login port tagging for parallel stacks, remote-keyed collision checks, and Flag Bridge running several fleets on their own hosts and repos. Re-rated F in §2.4 and Appendix D with the registry noted as planned. Raised by the operator.

**Corrections to claims in this repo's doctrine (verified from binary/docs/code)**
- `--effort ultracode` **is accepted** as a launch flag since Claude Code 2.1.203 (confirmed here on 2.1.260: `--effort bogus` warns "Valid values: low, medium, high, xhigh, max"; `--effort ultracode` does not warn). CLAUDE.md's "rejects ultracode" is stale. The persisted `effortLevel` setting and `CLAUDE_CODE_EFFORT_LEVEL` reportedly still do not accept it (docs, not re-verified here).
- `claude agents --json` exposes `status`/`state` only for **background** sessions (probe: a `--bg` session showed `status: idle, state: done`; the interactive session showed only pid/cwd/kind/sessionId/name).
- v3 plan: "quota-aware scheduling + multi-account awareness … nothing ships it" is wrong — claude-swap (auto), Gas Town `gt account` + quota_dog, agent-deck `switch-account` (manual), Orca (manual), proxy-style teamclaude/claude-rotate/llmux, and cc-switch for API providers all exist. What remains unique is the coupling to a supervisor and the lock-protocol invariants.
- v3 plan: "the only commercial peer offering self-hosted workers, Warp Oz" is out of date — Cursor self-hosted cloud agents (Mar 2026), Anthropic self-hosted environments (public beta), Copilot on ARC runners, Managed Agents self-hosted sandboxes.
- v3 plan Phase 0 premise: background-session reliability is an open issue (#75037, since 2026-07-06).

**Corrections the adversarial verifiers made to the research agents (see Appendix D2 for the full list; confirmed=92, corrected=37, refuted=1, unverifiable=3)**
- The ToS agent's "no February-2026 terms change" was **refuted**: the docs mirror shows the legal-and-compliance page gained its OAuth/third-party section on 2026-02-18 with stricter wording, softened 2026-04-04.
- herdr: CAO's backend subscribes to broadcast `pane.updated`, not per-pane `pane.agent_status_changed` (docs wording was stale).
- Gas Town: 30-min hung-session/GUPP thresholds confirmed from code; the Yegge "burned down" quote was unverifiable for one verifier and confirmed by another from the 2026-08-04 essay.
- Agent Orchestrator: merge-conflict nudges *do* paste into a needs-input session (`sessionguard.NudgeUrgent`); multi-account/OAuth usage tracking lives in open PR #4813, not on main.
- Paperclip: a pty-driven, screen-scraping driver does exist, confined to the interactive `claude setup-token` login flow.
- oh-my-claudecode: `omc team` adds `--bare` conditionally when `ANTHROPIC_API_KEY` is set; readiness is an idle-prompt regex plus a file handshake, not banner detection.
- Gas City: no explicit "no stall detection" statement exists in the engdocs; the limitation is inferred from `GetLastActivity()` returning zero → idle detection silently no-ops.
- agent-deck: `hook_handler.go` auto-emits `permissionDecision: allow` for `PermissionRequest` in bypass-launched sessions; `internal/selfheal` is observe-only but `internal/session/reviver.go` does act (re-attaches dead control pipes).

---

## Appendix A — Claude Code 2.1.260 ground-truth probes (this container, 2026-09-04)

- `claude --version` → `2.1.260 (Claude Code)`.
- `claude --help` lists: `--bg, --background` (prints an id that `attach`, `logs`, `stop`, `rm` take; `claude agents` lists them; `--resume <id>` continues in background), `--remote-control [name]`, `--cloud`, `-w, --worktree`, `-p --input-format stream-json --output-format stream-json`, `--include-hook-events`, `--include-partial-messages`, `--permission-prompts host|none`, `--max-budget-usd`, `--prompt-suggestions [true|false]`, `--autocompact`, `--bare`, `--restricted`, `--safe-mode`. Subcommands: `agents`, `attach <id>`, `logs <id>`, `respawn [id]|--all`, `rm <id>`, `stop|kill <id>`, `ultrareview`, `gateway`, `self-hosted-runner` (per docs), `setup-token`.
- `claude agents --json` (live): the interactive session appears as `{pid, cwd, kind: "interactive", startedAt, sessionId, name}` with **no** status field. A throwaway `claude --bg --permission-mode plan` session appeared as `{…, kind: "background", status: "idle", state: "done"}`; `claude logs <id>` returned raw ANSI screen bytes (so a `--bg` session is a TUI in a pty owned by Claude's own background service). Probe session stopped and removed afterwards.
- `--effort bogus -p …` → `Warning: Unknown --effort value 'bogus' — ignoring it and using the default effort. Valid values: low, medium, high, xhigh, max.` `--effort ultracode -p …` → no warning (accepted).

## Appendix B — Method and caveats

- **Workflow 1 — survey** (7 agents, 55 min, ~1.7M tokens, 789 tool calls): one repo-inventory agent grounding NOSTROMO's 15 capability dimensions in file:line evidence; six web lanes (first-party Claude Code surfaces; OSS Claude Code fleet managers; general multi-agent frameworks; commercial fleet products; observability/usage/multi-account; remote control/Slack/fleet consoles). 181 candidates.
- **Workflow 2 — deep-read + adversarial verify + completeness critic** (33 agents, 2 h 34 min, ~6.3M tokens, 2,516 tool calls): 15 deep-reads (herdr, Gas Town, amux, CAO, Untrivial AO, Paperclip, Multica, repomon, Symphony, Agent Farm/ntm, OMC, claude-swap cluster, Paseo, Harness Remote/Happy, Claude Code first-party surfaces, Anthropic terms), each followed by an independent refuter working from primary sources, then a critic asking what was missing.
- **Workflow 3 — gap fill** (8 agents, 43 min, ~1.5M tokens, 721 tool calls): the critic's supervisor-class omissions — agent-deck, Gas City, Omnigent, Orca (+cmux, Superset), no_human (+kandev, Agent of Empires), cc-switch (+sub2api, CLIProxyAPI) — with verifiers on agent-deck and Gas City.
- **Verification totals across 22 deep-reads:** confirmed=92, corrected=37, refuted=1, unverifiable=3. Corrections were overwhelmingly scope/precision (exact argv, file paths, counts); one claim was refuted (Part 5).
- **Repo ground truth:** inventory from this checkout; `cargo test --locked` for broker and flagbridge at `source-revision-0335`; binary probes in Appendix A.
- **Caveats.** The research container's egress proxy blocked most vendor domains (cognition/devin, cursor, warp, factory, openai, jules, coder, zed, kiro, replit, augment, amp, slack, medium/substack, most tech press) and the GitHub REST API; GitHub HTML, raw.githubusercontent.com, code.claude.com and registry.npmjs.org were reachable. Commercial-product facts therefore rest on search snippets (low/medium confidence) and are not load-bearing for the verdict. Star counts and dates are as rendered on GitHub on 2026-09-04; the fetch summariser mis-guessed years on undated GitHub pages several times and was overridden by "Commits on <Mon> <d>, <year>" headers. WebSearch quota was exhausted partway through Workflow 2, so later verifiers worked from fetched primary pages only. NOSTROMO's runtime artefacts (`reports/`, `logs/`) are not in the checkout, so "no performance data" means none committed.

## Appendix C — Candidate index (181 candidates from the six survey lanes)

Ratings and notes are the survey agents' first-pass assessments (not all were deep-read or verified). "Covers" lists the NOSTROMO dimensions the agent judged covered at least partially.

#### Lane A · Claude Code first-party surfaces (18 candidates)

| Candidate | Licence | Status | Last activity | Popularity | Mechanism | Covers | Conf. |
|---|---|---|---|---|---|---|---|
| [Claude Code CLI (anthropics/claude-code repo + @anthropic-ai](https://github.com/anthropics/claude-code) | proprietary | active | 2026-09-03 (comm | 144k stars / 23k forks | Closed-source TypeScript CLI distributed as a native installer / npm package. The public GitHub repo holds ONL | D15 | hig |
| [Claude Code agent teams (lead + teammates, shared task list,](https://code.claude.com/docs/en/agent-teams) | proprietary | preview | v2.1.260 changel | n/a (feature of the 14 | Experimental, off by default (`CLAUDE_CODE_EXPERIMENTAL_AGENT_TEAMS=1`). One session is the lead; teammates ar | D3,D5,D9 | hig |
| [Claude Code agent view + background sessions (`claude agents](https://code.claude.com/docs/en/agent-view) | proprietary | preview | v2.1.259/2.1.260 | n/a (CLI feature); ope | Research preview. A background supervisor daemon (auto-started; `claude daemon status/stop`) hosts every backg | D3,D9,D14 | hig |
| [Claude Code cross-session messaging (`SendMessage` / `ListAg](https://code.claude.com/docs/en/cross-session-messaging) | proprietary | active | v2.1.248 (Bedroc | n/a (on by default sin | Each session (interactive AND `claude -p`, but not `--bare`) binds a Unix-domain inbox socket (`/tmp/cc-socks- | D1,D3,D5,D9 | hig |
| [Claude Code hooks (33 lifecycle events; command / http / mcp](https://code.claude.com/docs/en/hooks) | proprietary | active | v2.1.251 added P | n/a (core CLI feature; | Settings-declared handlers fired at: SessionStart, Setup, SessionEnd, UserPromptSubmit, UserPromptExpansion, P | D3,D11 | hig |
| [Claude Code Remote Control (`claude remote-control` / `--rem](https://code.claude.com/docs/en/remote-control) | proprietary | active | v2.1.260 (`/advi | n/a; available on all  | Local session registers with the Anthropic API over outbound HTTPS only and polls for work; web/mobile clients | D9,D10 | hig |
| [Claude Code on the web / cloud sessions (`--cloud`, `--telep](https://code.claude.com/docs/en/claude-code-on-the-web) | proprietary | preview | v2.1.243 `/statu | n/a; Pro/Max/Team + En | Sessions run in Anthropic-managed isolated VMs (or on your own compute via `claude self-hosted-runner` in a Te | D10,D14 | hig |
| [Claude Code Routines (`/schedule`, claude.ai/code/routines, ](https://code.claude.com/docs/en/routines) | proprietary | preview | CLI GitHub-trigg | n/a; Pro/Max/Team/Ente | A saved prompt + repos + connectors + environment executed as a fresh cloud session (or self-hosted environmen | D6,D10 | hig |
| [Claude Code in-session autonomy primitives: `/loop` + CronCr](https://code.claude.com/docs/en/scheduled-tasks) | proprietary | active | `/goal` idle che | n/a (bundled skills/to | `/loop [interval] [prompt//skill]` schedules a session-scoped cron (1-minute floor, jitter, 7-day expiry, max  | D3,D6,D8 | hig |
| [Claude Code dynamic workflows (`Workflow` tool, `ultracode`,](https://code.claude.com/docs/en/workflows) | proprietary | active | `/workflow-autho | n/a; all paid plans +  | Claude writes a JavaScript orchestration script (`agent()`, `pipeline()`, `parallel()`, `phase()`, `args`) tha | D7,D15 | hig |
| [Claude Agent SDK (Python `claude-agent-sdk`, TypeScript `@an](https://code.claude.com/docs/en/agent-sdk/overview) | MIT (anthropics/claude | active | Python repo 835  | Python SDK 8.0k stars; | Libraries that spawn the (bundled, proprietary) Claude Code CLI as a subprocess and expose its agent loop in-p | D2,D9 | hig |
| [Claude Managed Agents (hosted agent harness REST API)](https://platform.claude.com/docs/en/managed-agents/overview) | proprietary | preview | Beta under `mana | n/a; enabled by defaul | Anthropic runs the harness, sandbox (cloud or self-hosted sandbox on your infra) and server-side session log.  | D2,D6 | hig |
| [Claude Code usage / limit surfaces (`/usage`, statusline `ra](https://code.claude.com/docs/en/costs) | proprietary | active | `/usage` Loops b | n/a (core CLI) | `/usage` shows Session token/cost block, plan usage bars (5-hour session window + weekly window), attribution  | D8 | hig |
| [Claude Code multi-account support / account switching (NOT s](https://code.claude.com/docs/en/authentication) | proprietary | dormant | Open feature req | Third-party fillers re | Claude Code stores one claude.ai login per config directory (macOS Keychain or `~/.claude/.credentials.json` 0 | – | med |
| [Claude Code OpenTelemetry export (metrics, events, beta trac](https://code.claude.com/docs/en/monitoring-usage) | proprietary | active | Docs current; tr | n/a (core CLI; 'works  | `CLAUDE_CODE_ENABLE_TELEMETRY=1` + standard `OTEL_*` exporters (otlp grpc/http, prometheus, console). Metrics: | D11 | hig |
| [Claude Code headless mode (`claude -p`, `--output-format str](https://code.claude.com/docs/en/headless) | proprietary | active | `--permission-pr | n/a (core CLI; the Age | `-p` runs one prompt (stdin ≤10 MB) and exits 0/non-zero; `--output-format json/stream-json` (NDJSON: `system/ | D2,D9 | hig |
| [Claude Code channels (`--channels plugin:telegram|discord|im](https://code.claude.com/docs/en/channels) | proprietary (CLI); cha | preview | Research preview | n/a; Pro/Max on by def | A channel is an MCP server (installed as a plugin, run with Bun) that pushes events into an already-running se | D10 | hig |
| [Claude Code Desktop app (Code tab: parallel worktree session](https://code.claude.com/docs/en/desktop) | proprietary | active | Docs current (Li | n/a (macOS universal,  | Each Code-tab session is an independent conversation in its own git worktree (`.claude/worktrees/`, configurab | D11,D14 | hig |

#### Lane B · Open-source Claude Code fleet managers (43 candidates)

| Candidate | Licence | Status | Last activity | Popularity | Mechanism | Covers | Conf. |
|---|---|---|---|---|---|---|---|
| [amux (mixpeek/amux)](https://github.com/mixpeek/amux) | MIT + Commons Clause ( | active | 2026-09-04 (comm | 383 stars / 46 forks | Single Rust binary (4 crates) on :8824 + SQLite; tmux 3.2+ default terminal backend (optional herdr backend);  | D1,D3,D5,D10,D11,D13,D15 | hig |
| [repomon (+ repomind orchestrator)](https://github.com/AliHamzaAzam/repomon) | Apache-2.0 | active | 2026-08-29 (v0.8 | 17 stars (846 commits) | Five Rust crates + Tauri desktop; `repomond` daemon (SQLite, file watchers, git ops, JSON-RPC); tmux-backed 'l | D1,D3,D4,D5,D9,D10,D13,D14 | med |
| [Gas Town (steveyegge/gastown)](https://github.com/steveyegge/gastown) | MIT | active | 2026-07-23 (last | 17.9k stars / 1.7k for | Go 1.26+; tmux 3.0+ long-lived sessions; Beads git-backed issue ledger (gt-xxxxx ids) + SQLite + Dolt for coor | D1,D3,D4,D5,D6,D13,D14 | hig |
| [herdr](https://github.com/herdrdev/herdr) | Apache-2.0 | active | 2026-09-04 | 35.3k stars / 2.6k for | Single Rust binary; background server daemon owns the agents' PTYs (no wrapping of claude/codex/cursor/opencod | D1,D5,D9,D10,D13 | hig |
| [Overstory (archived) → Warren](https://github.com/jayminwest/overstory) | MIT | dead | archived read-on | 1.3k stars | Workers spawned as `claude -p --output-format stream-json` subprocesses (NDJSON parsed to a web UI via `ov ser | D2,D3,D5,D7,D9,D13 | hig |
| [Claude Code Agent Farm](https://github.com/Dicklesworthstone/claude_code_agent_farm) | MIT (with OpenAI/Anthr | active | 2026-09-01 (docs | 916 stars / 93 forks | Python orchestrator typing `cc` (alias for `ENABLE_BACKGROUND_TASKS=1 claude --dangerously-skip-permissions`)  | D1,D3,D5,D15 | hig |
| [ntm — Named Tmux Manager](https://github.com/Dicklesworthstone/ntm) | MIT + rider | active | 2026-09-04 | 435 stars / 70 forks | Go; spawns/tiles labelled multi-agent tmux sessions; `--robot-*` machine-readable outputs; `ntm serve` REST/We | D1,D5,D9,D10,D13,D14 | hig |
| [Agent Orchestrator (Untrivial-ai)](https://github.com/Untrivial-ai/agent-orchestrator) | Apache-2.0 | active | 2026-09-04 | 10.9k stars / 1.5k for | Local daemon monitors agent activity and source-control state; persistent project orchestrator plans tasks, sp | D3,D4,D5,D6,D13,D14 | med |
| [CLI Agent Orchestrator (awslabs/cli-agent-orchestrator)](https://github.com/awslabs/cli-agent-orchestrator) | Apache-2.0 | active | 2026-09-03 | 1.2k stars / 254 forks | Local `cao-server` starts provider CLIs (Claude Code, Kiro, Codex, Antigravity, Hermes, Kimi, MiniMax, Copilot | D1,D4,D10,D13 | med |
| [Tmux-Orchestrator (Jedward23)](https://github.com/Jedward23/Tmux-Orchestrator) | MIT | dormant | 2025-07-14 (10 c | 1.8k stars / 334 forks | Shell scripts (`send-claude-message.sh`, `schedule_with_note.sh`) plus prompt docs; three-tier Claude hierarch | D1,D3,D4,D5,D6 | hig |
| [claude-tmux-orchestration (primeline-ai)](https://github.com/primeline-ai/claude-tmux-orchestration) | MIT | dormant | built 2026-03; ' | 39 stars | Six-step worker spawn (tmux window → claude with ORCHESTRATOR_WORKER_ID → boot poll ≤60 s → model switch → pro | D1,D3,D15 | med |
| [claude-swap](https://github.com/realiti4/claude-swap) | MIT | active | 2026-09-02 | 2.3k stars / 244 forks | Python 3.12+; swaps Claude Code credentials in platform storage while holding the same credential locks Claude | D8 | hig |
| [Claudexor](https://github.com/razzant/claudexor) | MIT | active | 2026-09-04 (v3.9 | 432 stars / 1,648 comm | Runs vendor CLIs headlessly via typed harness adapters (Claude Code, Codex, Cursor, OpenCode, Antigravity, raw | D2,D8,D13,D15 | hig |
| [ccmux (epilande)](https://github.com/epilande/ccmux) | MIT | active | 2026-09-04 | 159 stars / 126 commit | Background daemon on 127.0.0.1:2269 merges three signals — hook-based session markers, JSONL transcript parsin | D1,D11,D14 | hig |
| [CCManager (kbwo/ccmanager)](https://github.com/kbwo/ccmanager) | MIT | active | 2026-09-02 (v4.3 | 1.2k stars / 756 commi | TypeScript CLI; owns each agent in its own PTY (no tmux); per-agent tailored state detection from terminal out | D1,D11,D14 | hig |
| [claude-squad (smtg-ai)](https://github.com/smtg-ai/claude-squad) | AGPL-3.0 | active | 2026-08-20 (v1.0 | 8.4k stars / 617 forks | Go TUI (`cs`); each agent (Claude Code, Codex, Gemini, Aider, Amp, OpenCode) runs in an isolated tmux session  | D1,D14 | hig |
| [agent-deck](https://github.com/asheshgoplani/agent-deck) | MIT | active | 2026-08-24 (v1.1 | 835 stars / 143 forks  | tmux-backed sessions (`agentdeck_*`); status via native agent hooks with scraping fallback → running/waiting/i | D1,D3,D8,D10,D14 | med |
| [Cyclops](https://github.com/cyclops-team/cyclops) | MIT | active | 2026-09-04 (v1.0 | 10 stars / 925 commits | Rust daemon; append-only fsync'd journal before a message is accepted; three states Accepted → Notified (wake  | D5,D9 | med |
| [hcom](https://github.com/aannoo/hcom) | MIT | unknown | unknown (405 com | 476 stars / 71 forks | Claude Code (and 10 other CLI) hooks record activity to a local SQLite DB and deliver messages from it; messag | D5,D3 | med |
| [oh-my-claudecode (OMC)](https://github.com/Yeachan-Heo/oh-my-claudecode) | MIT | active | 2026-09-03 (v5.2 | 39k stars / 4,587 comm | Two surfaces: in-session plugin (native Team pipeline team-plan→prd→exec→verify→fix, /autopilot, /ralph persis | D1,D3,D4 | hig |
| [ralph-claude-code (frankbria)](https://github.com/frankbria/ralph-claude-code) | MIT | active | 2026-07-10 (v0.1 | 9.6k stars | Bash orchestration layer re-invoking the Claude Code CLI with .ralph/PROMPT.md; tmux live dashboard (loop coun | D3,D6,D8 | hig |
| [ralph (snarktank) / Ralph Wiggum loops](https://github.com/snarktank/ralph) | MIT | dormant | 2026-02-02 | 21.7k stars / 2.1k for | `while true` bash loop spawning a fresh Amp or Claude Code instance per iteration; picks highest-priority inco | D6 | hig |
| [Paperclip](https://github.com/paperclipai/paperclip) | MIT | active | 2026-09-04 | 80k stars / 14.7k fork | Node.js server + React UI; agents wake on scheduled heartbeats or events to claim tickets; adapters for Claude | D3,D6,D8,D9,D10,D11 | hig |
| [Multica](https://github.com/multica-ai/multica) | Multica License (Apach | active | 2026-09-04 (v0.4 | 48.8k stars / 6.3k for | Go backend (Chi + WS) + PostgreSQL; agent daemon runs next to your code and spawns 26 agent CLIs (Claude Code, | D3,D6,D10,D11,D14 | hig |
| [Symphony (OpenAI)](https://github.com/openai/symphony) | Apache-2.0 | preview | 2026-08-12 (v0.0 | 27k stars / 2.8k forks | SPEC.md + Elixir/BEAM reference implementation; polls a work board (Linear) and spawns one Codex agent per tas | D2,D3,D6 | hig |
| [ccswarm](https://github.com/nwiizo/ccswarm) | MIT | active | 2026-07-27 | 149 stars / 15 forks / | Rust workspace (ccswarm + ai-session crates); drives provider CLIs (Claude Code, Codex) through declarative YA | D2,D4,D11,D13 | med |
| [claude-code-hooks-multi-agent-observability (disler)](https://github.com/disler/claude-code-hooks-multi-agent-observability) | unknown (no licence vi | dormant | 2026-02-08 | 1.5k stars / 385 forks | Python hook scripts for 12 Claude Code hook events → HTTP POST → Bun/TypeScript server (:4000) → SQLite → WebS | D11 | hig |
| [Happy (slopus/happy; happy-cli archived)](https://github.com/slopus/happy) | MIT | active | 2026-09-02 (happ | 23.6k stars / 2.0k for | `happy claude` wraps the CLI: local mode spawns the claude binary in a node-pty; remote mode switches to the C | D10,D9,D1 | hig |
| [Claude-Code-Remote (JessyTsui)](https://github.com/JessyTsui/Claude-Code-Remote) | MIT | dormant | 2025-12-06 | 1.3k stars / 137 forks | Claude Code Stop/notification hooks run claude-hook-notify.js to broadcast to email (SMTP/IMAP), Telegram, LIN | D10,D1 | hig |
| [Omnara](https://github.com/omnara-ai/omnara) | Apache-2.0 | active | 2026-09-04 | 2.8k stars / 216 forks | Now 'the open-source alternative to Claude Managed Agents': BYO API keys/any OpenAI-compatible endpoint, Docke | D10,D3 | med |
| [Paseo](https://github.com/getpaseo/paseo) | Apache-2.0 | active | 2026-09-04 | 16k stars / 1.8k forks | Local daemon runs Claude Code, Codex, Copilot, OpenCode, Pi with their native CLIs and your credentials; deskt | D10,D14 | med |
| [codecast](https://github.com/codecast-sh/codecast) | MIT | unknown | unknown (4,301 c | 30 stars | Background daemon watches agent history files (e.g. ~/.claude/projects/**/*.jsonl) for Claude Code, Codex, Cur | D11,D10,D15 | low |
| [Nimbalyst (successor to Crystal)](https://github.com/nimbalyst/nimbalyst) | MIT (went MIT 2026-04- | active | 2026-09-03 (v0.7 | 1.6k stars (Nimbalyst) | Electron desktop (macOS/Windows/Linux); parallel Claude Code/Codex/OpenCode/Copilot sessions each in its own g | D14,D10 | hig |
| [Vibe Kanban (BloopAI)](https://github.com/BloopAI/vibe-kanban) | Apache-2.0 | dormant | 2026-04-24 (v0.1 | 28.0k stars / 3.0k for | Rust backend + React; kanban issues; each workspace = git worktree + branch + terminal + dev server; executors | D14,D6 | hig |
| [Aperant (formerly Auto-Claude)](https://github.com/AndyMik90/Auto-Claude) | AGPL-3.0 | dormant | 2026-06-14 ('com | 14.6k stars / 1.9k for | Electron + Claude Agent SDK (Vercel AI SDK v6 layer); spec → planner → coder (parallel subagents) → QA reviewe | D2,D14,D5 | hig |
| [Ruflo (formerly claude-flow, ruvnet)](https://github.com/ruvnet/ruflo) | MIT | active | 2026-09-02 (v3.3 | 70.4k stars / 8.4k for | Registers as an MCP server (~210 tools) plus 27 Claude Code hooks; Rust/TypeScript with WASM agent sandboxes;  | D4 | med |
| [claude-code-orchestrator / cco (mohsen1)](https://github.com/mohsen1/claude-code-orchestrator) | MIT | dormant | 2026-01-24 (v1.3 | 19 stars / 111 commits | Claude Agent SDK headless sessions with resume; Director → Engineering Managers → Workers (or flat Coordinator | D2,D5,D6 | med |
| [xum (formerly coder/mux)](https://github.com/coder/xum) | AGPL-3.0 | active | 2026-09-02 (v0.2 | 2.0k stars / 135 forks | Electron + React desktop app with a custom agent loop calling model APIs directly (Sonnet/Opus, GPT-5, Grok, O | D14 | med |
| [Conductor (Melty Labs)](https://conductor.build) | proprietary (free down | active | unknown (site eg | qualitative: widely re | Closed-source Mac app from a YC S24 team; each task gets its own git worktree, branch, terminal, diff and revi | D14 | low |
| [Microsoft Amplifier](https://github.com/microsoft/amplifier) | MIT | active | 2026-09-03 | 3.1k stars / 258 commi | Now an independent modular agent runtime ('kernel' + bundles, `amplifier session` commands); the earlier Claud | – | med |
| [SuperClaude Framework](https://github.com/SuperClaude-Org/SuperClaude_Framework) | MIT | active | 2026-08-21 | 23.9k stars / 2.0k for | Configuration framework injected into one Claude Code session: 30 slash commands, 20 agents, 7 behavioral mode | – | hig |
| [ccpm (automazeio)](https://github.com/automazeio/ccpm) | MIT | dormant | 2026-03-18 | 8.4k stars / 837 forks | agentskills.io-compatible skill: PRD → epic → GitHub Issues → parallel Task subagents in git worktrees (up to  | D6 | hig |
| [claude-code-kanban (NikiforovAll)](https://github.com/NikiforovAll/claude-code-kanban) | MIT | unknown | unknown (290 com | 55 stars | `npx claude-code-kanban` watches ~/.claude task/conversation files, streams to a browser via SSE; moving cards | D11 | low |

#### Lane C · General multi-agent frameworks and coding-agent platforms (34 candidates)

| Candidate | Licence | Status | Last activity | Popularity | Mechanism | Covers | Conf. |
|---|---|---|---|---|---|---|---|
| [awslabs/cli-agent-orchestrator (CAO)](https://github.com/awslabs/cli-agent-orchestrator) | Apache-2.0 | active | v2.5.0 released  | 1.2k stars, 393 commit | Local FastAPI `cao-server` spawns provider CLIs (Claude Code, Kiro CLI, Codex CLI, Copilot CLI, Cursor CLI, Ki | D1,D3,D5,D6,D13,D14 | hig |
| [Claude Code native multi-session features (Agent Teams, agen](https://code.claude.com/docs/en/agent-teams) | proprietary | preview | Docs describe Ag | Bundled with Claude Co | Agent Teams (gated by CLAUDE_CODE_EXPERIMENTAL_AGENT_TEAMS=1): a lead session spawns teammates that are full i | D3,D5,D7,D9,D10,D11,D15 | hig |
| [OpenHands (Agent Canvas + Software Agent SDK + Agent Server,](https://github.com/OpenHands/OpenHands) | MIT | active | v1.16.0 released | 86.2k stars | Its own agent harness calls LLM APIs (any provider via litellm) and runs in a sandboxed runtime; the Agent Ser | D2,D10,D11,D14 | med |
| [goose (Agentic AI Foundation / Linux Foundation, ex-Block)](https://github.com/aaif-goose/goose) | Apache-2.0 | active | v1.49.0 released | 53.9k stars | Rust agent (CLI + desktop + `goosed` server) calling 15+ LLM providers. Recipes with `sub_recipes` let a 'Lead | D2,D7,D13 | med |
| [Cline (with the Roo Code lineage folded back in)](https://github.com/cline/cline) | Apache-2.0 | active | core v4.1.17 and | 67.5k stars, 7,205 com | Own agent wrapping any LLM API (Anthropic, OpenAI, Bedrock, OpenAI-compatible). Ships as CLI (`npm i -g cline` | D5,D7,D10,D14 | hig |
| [Kilo Code (Orchestrator mode -> subagents, Agent Manager, Ki](https://github.com/Kilo-Org/kilocode) | MIT | active | v7.5.13 released | 27.2k stars | VS Code/JetBrains extension plus `@kilocode/cli` (a fork of OpenCode) calling 500+ models through Kilo's gatew | D5,D7,D14 | med |
| [LangGraph (+ langgraph-supervisor, Deep Agents)](https://github.com/langchain-ai/langgraph) | MIT | active | langgraph 1.2.11 | 41k stars, 7,069 commi | Low-level state-graph runtime: nodes/edges over a typed state, checkpointer persistence per thread giving 'dur | D4,D6,D7,D9 | hig |
| [CrewAI](https://github.com/crewAIInc/crewAI) | MIT | active | 1.15.20 released | 58.1k stars, 2,825 com | Role-playing agents grouped into Crews with sequential or hierarchical process — hierarchical 'automatically a | D4,D6,D7 | hig |
| [AutoGen (Microsoft, maintenance mode) / AG2 (community fork)](https://github.com/ag2ai/ag2) | AutoGen: MIT (code) +  | dormant | AutoGen README:  | AutoGen 60.8k stars (f | AutoGen v0.4 event-driven core is frozen; 'New users should start with Microsoft Agent Framework'. AG2 continu | D4,D7,D9 | hig |
| [Microsoft Agent Framework](https://github.com/microsoft/agent-framework) | MIT | active | python-1.17.0 re | 13.3k stars | Merger of Semantic Kernel's enterprise plumbing and AutoGen's orchestration ideas: agents plus graph-based wor | D6,D7,D9,D11 | med |
| [OpenAI Agents SDK (+ Temporal integration)](https://github.com/openai/openai-agents-python) | MIT | active | v0.22.0 released | 29.2k stars | Agents with tools, handoffs and agents-as-tools (manager pattern), Sessions for automatic conversation persist | D6,D7,D9 | med |
| [Google ADK (Agent Development Kit)](https://github.com/google/adk-python) | Apache-2.0 | active | v2.8.0 released  | 21.4k stars | Code-first agents composed into hierarchies; deterministic workflow agents SequentialAgent / ParallelAgent / L | D6,D7,D9 | hig |
| [MetaGPT](https://github.com/FoundationAgents/MetaGPT) | MIT | dormant | Last release v0. | 70.2k stars, 6,367 com | Assigns GPT roles (product manager, architect, project manager, engineer) that follow 'carefully orchestrated  | D7 | hig |
| [CAMEL-AI OWL (Optimized Workforce Learning) / CAMEL](https://github.com/camel-ai/owl) | Apache-2.0 | dormant | OWL: only automa | OWL 20.1k stars, 649 c | Built on CAMEL: a Workforce architecture with a planning/coordinator agent dispatching tasks to worker agents  | D7 | med |
| [smolagents (Hugging Face)](https://github.com/huggingface/smolagents) | Apache-2.0 | active | v1.26.0 released | 29.2k stars | ~1,000-line core: CodeAgent writes Python actions; multi-agent hierarchies via managed agents; sandboxed execu | D7 | med |
| [Agno (+ AgentOS)](https://github.com/agno-agi/agno) | Apache-2.0 | active | v3.0.6 released  | 42.0k stars | Python SDK plus AgentOS runtime: REST API (50+ endpoints, SSE/websockets), Postgres for state and traces, MCP  | D6,D7,D10 | med |
| [Mastra](https://github.com/mastra-ai/mastra) | Apache-2.0 (core) + Ma | active | @mastra/core@1.6 | 27.7k stars | Agents, tools, RAG, evals and workflows in TypeScript; workflows suspend/resume with execution state persisted | D6,D7,D9 | hig |
| [mini-SWE-agent / SWE-agent (Princeton/Stanford)](https://github.com/SWE-agent/mini-swe-agent) | MIT | active | v2.4.6 released  | 7.0k stars (mini); SWE | 'The 100 line AI agent that solves GitHub issues'; bash-only tool loop; supports all models via litellm/openro | D14 | med |
| [Aider](https://github.com/Aider-AI/aider) | Apache-2.0 | dormant | Last tagged rele | 48.7k stars, 13,138 co | CLI that edits a git repo with an LLM (architect/editor two-model mode, repo map via tree-sitter, `--message`  | – | med |
| [Plandex](https://github.com/plandex-ai/plandex) | MIT | dormant | Last commit 2025 | 15.6k stars, 1,483 com | Go CLI + self-hostable server; plan/tell/build phases, cumulative diff sandbox, 2M-token effective context wit | – | hig |
| [Continue (continuedev/continue)](https://github.com/continuedev/continue) | Apache-2.0 | dead | Repository read- | 35.8k stars | VS Code/JetBrains extension and `cn` CLI with headless/background 'continuous AI' agents; README now states 'T | – | hig |
| [Roo Code (Orchestrator / Boomerang mode)](https://github.com/RooCodeInc/Roo-Code) | Apache-2.0 | dead | Extension shut d | 24.3k stars; ~3M insta | README: 'The Roo Code Extension was shut down on May 15th', recommending ZooCode (community fork) and Cline. O | – | hig |
| [Devon (entropy-research) and Codel (semanser)](https://github.com/entropy-research/Devon) | AGPL-3.0 (both) | dead | Devon last commi | Devon 3.5k stars (879  | Devon: single 'open-source pair programmer' agent with multi-file editing and codebase exploration, Electron U | – | hig |
| [Sweep](https://github.com/sweepai/sweep) | proprietary (Sweep Ent | dead | README repurpose | 7.7k stars, 10,258 com | Formerly a GitHub-app agent turning issues into PRs; now the repo hosts marketing for a JetBrains plugin under | – | hig |
| [Refact (smallcloudai/refact -> JegernOUTT/refact)](https://github.com/smallcloudai/refact) | BSD-3-Clause | dormant | smallcloudai/ref | 3.5k stars (archived o | Local-first resident daemon (Rust engine + IDE plugins) that 'plans, executes, and iterates until it achieves  | – | med |
| [Tabby (TabbyML)](https://github.com/TabbyML/tabby) | Apache-2.0 (with ee/ d | active | v0.32.0 stable 2 | 33.9k stars | Rust self-hosted Copilot alternative: completion + chat server with repo indexing, Answer Engine, IDE plugins; | – | med |
| [Qwen Code (Alibaba) and Kimi Code CLI (Moonshot)](https://github.com/QwenLM/qwen-code) | Apache-2.0 (both) | active | Qwen Code v0.23. | Qwen Code 27.6k stars; | Qwen Code: originally based on Gemini CLI v0.8.2, now independent; multi-protocol (OpenAI/Anthropic/Gemini/Qwe | D2,D7 | med |
| [Letta (formerly MemGPT)](https://github.com/letta-ai/letta) | Apache-2.0 | active | v0.16.8 released | 24.6k stars | Agent server (`letta server`, REST API) where each agent has persistent, self-editing memory and identity acro | D6 | med |
| [Dify and Flowise (visual LLM-app / agent-workflow builders)](https://github.com/langgenius/dify) | Dify: 'Dify Open Sourc | active | Dify v1.17.0 rel | Dify 154.4k stars; Flo | Dify: visual canvas for agentic workflows/RAG with function-calling/ReAct agents, tools, sandboxed agent execu | D9 | hig |
| [Temporal (durable execution) as an agent runner](https://github.com/temporalio/temporal) | MIT (server and SDKs) | active | Continuous relea | Server 22.8k stars; Py | Deterministic Workflows (replayed from event history; 'Workflow code must be deterministic') orchestrate non-d | D2,D3,D6 | med |
| [Inngest AgentKit](https://github.com/inngest/agent-kit) | Apache-2.0 | dormant | Last commit 2026 | 926 stars, 209 commits | 'Build multi-agent networks in TypeScript with deterministic routing and rich tooling via MCP': Agents (LLM ca | D6,D7,D9 | med |
| [Restate](https://github.com/restatedev/restate) | BSL-1.1 (Business Sour | active | v1.7.8 released  | 4.4k stars | Single-binary Rust runtime that journals each `ctx.run()` before execution so crashed handlers replay and skip | D2,D6,D13 | hig |
| [kagent + agentgateway (Kubernetes-native agent runtime and a](https://github.com/kagent-dev/kagent) | Apache-2.0 (both) | active | kagent v0.10.0-r | kagent 3.7k stars (CNC | kagent: declare Agent, ModelConfig and ToolServer as Kubernetes CRDs; a controller runs them (engine based on  | D8,D9,D14 | hig |
| [Dagger container-use](https://github.com/dagger/container-use) | Apache-2.0 | active | Commits 2026-08- | 4.0k stars | MCP server powered by Dagger: each agent gets a fresh container in its own git branch, so many agents (Claude  | D5,D11,D14 | hig |

#### Lane D · Commercial / hosted fleet products (21 candidates)

| Candidate | Licence | Status | Last activity | Popularity | Mechanism | Covers | Conf. |
|---|---|---|---|---|---|---|---|
| [Devin (Cognition) — Devin 2.2 / MultiDevin / Auto-Triage / D](https://devin.ai) | proprietary | active | 2026-08 (release | Cognition raised $400M | Each Devin session runs in its own cloud VM (Cognition-hosted). MultiDevin (rolled out Feb 2026): one 'manager | D2,D3,D4,D5,D10,D11,D14 | med |
| [Devin Desktop (formerly Windsurf) / Devin Local / Cascade EO](https://windsurf.com) | proprietary | active | 2026-08-24 (chan | Windsurf user base inh | Cognition acquired Windsurf in mid-2025 and on 2026-06-02 shipped an OTA update renaming it Devin Desktop. Def | D1,D14,D15 | low |
| [Cursor Cloud Agents (background agents), Self-Hosted Cloud A](https://cursor.com/agents) | proprietary | active | 2026-09 (Septemb | github.com/cursor/curs | Cloud Agents clone the repo into Cursor-hosted VMs and run autonomously; secondary sources cite up to 8 agents | D2,D5,D10,D11,D13,D14 | med |
| [OpenAI Codex cloud + Codex app + Codex CLI](https://chatgpt.com/codex) | proprietary (cloud/app | active | 2026-09 (CLI rep | CLI 121.5k GitHub star | Codex cloud runs each task in an isolated sandbox with separate git state; teams queue several tasks at once ( | D2,D10,D14,D11 | med |
| [OpenAI Symphony (Codex orchestration spec + Elixir reference](https://github.com/openai/symphony) | Apache-2.0 | preview | 2026-04-27 relea | 27k GitHub stars withi | An orchestration framework/spec that 'turns project work into isolated, autonomous implementation runs, allowi | D2,D3,D5,D6,D13,D10 | hig |
| [Google Jules](https://jules.google) | proprietary | active | GA 2026-05-19 (G | google-labs-code/jules | Clones the repo into a Google-hosted cloud VM, writes a plan, makes multi-file changes, runs tests, opens a PR | D2,D14,D10 | low |
| [GitHub Copilot coding agent + Copilot app (cloud agent)](https://github.com/features/copilot) | proprietary | active | 2026-07-07 (Copi | GitHub's default agent | Assign a GitHub issue (or prompt from VS Code, Copilot chat apps in Slack/Teams, GitHub Mobile) to Copilot; it | D2,D5,D8,D10,D11,D13,D14 | med |
| [Warp Oz cloud agent platform + oz-agent-worker](https://www.warp.dev/oz) | proprietary (Oz platfo | active | 2026 (oz-agent-w | Warp repo 64.8k stars; | Oz orchestrates, observes and scales 'agent fleets across harnesses, environments and teams'. Runs are trigger | D2,D3,D10,D11,D12,D13,D14 | med |
| [Factory Droids (droid CLI, Droid Exec, Droid Computers)](https://factory.ai) | proprietary ('© Factor | active | 2026-04 ($150M S | github.com/Factory-AI/ | Droids run across the `droid` CLI, VS Code/JetBrains/Zed, Factory desktop/web app, a headless runner `droid ex | D2,D4,D10,D13,D14,D15 | med |
| [Anthropic Claude Code on the web + Remote Control + self-hos](https://code.claude.com/docs/en/claude-code-on-the-web) | proprietary | active | 2026-09 (docs re | Anthropic first-party; | Cloud sessions run in isolated Anthropic-managed VMs (or your own self-hosted runners) — `claude --cloud "task | D2,D5,D8,D9,D10,D13,D14,D15 | hig |
| [Anthropic Claude Managed Agents](https://platform.claude.com/docs/en/managed-agents/overview) | proprietary | preview | beta header mana | enabled by default for | Four concepts — Agent (model, system prompt, tools, MCP, skills), Environment (Anthropic cloud sandbox or self | D2,D9,D13 | hig |
| [Coder Tasks (deprecated) → Coder Agents (GA), Agent Relay, A](https://github.com/coder/coder) | AGPL-3.0 (core) + Code | active | 2026-09-01 (v2.3 | 14.4k GitHub stars | Coder Tasks wrapped external harnesses (Claude Code, Codex…) inside Coder workspaces and reported status throu | D2,D8,D9,D11,D12,D13,D14 | hig |
| [Terragon Labs (dead) — open-source snapshot terragon-oss](https://github.com/terragon-labs/terragon-oss) | Apache-2.0 (post-morte | dead | snapshot notice  | 259 GitHub stars for t | Cloud sandbox per task running Claude Code, OpenAI Codex, Amp or Gemini CLIs; GitHub auto-branch + PR creation | D2,D8,D10,D14 | hig |
| [Bloop (dead) / Vibe Kanban (sunsetting)](https://github.com/BloopAI/vibe-kanban) | Apache-2.0 | dead | company shutdown | vibe-kanban 28k stars; | Vibe Kanban (Rust backend + TS frontend) orchestrates Claude Code, Codex, Gemini CLI, GitHub Copilot, Amp and  | D1,D2,D5,D6,D13,D14 | hig |
| [Zed — External Agents (ACP agent servers), Zed 1.0 parallel ](https://zed.dev/docs/ai/external-agents) | GPL-3.0-or-later (edit | active | Zed 1.0 shipped  | 89.8k GitHub stars; AC | External agents run as separate 'agent server' processes speaking the Agent Client Protocol (JSON-RPC 2.0); in | D1,D13,D14,D15 | hig |
| [Amazon Kiro (Autonomous Agent, cloud sessions) / Amazon Q De](https://kiro.dev) | proprietary | active | 2026-05-07 inter | github.com/kirodotdev/ | Spec-driven development (prompt → structured spec → implementation with property-based verification). Surfaces | D2,D6,D7,D10,D14 | med |
| [Replit Agent 4](https://replit.com/ai) | proprietary | active | Agent 4 released | mass-market prompt-to- | Agent 4 adds an infinite design canvas, up to 10 simultaneous parallel agents, a kanban workflow, agent modes  | D2,D6,D10 | low |
| [Augment Code — Intent (coordinator/specialist/verifier) + Au](https://www.augmentcode.com) | proprietary (auggie LI | active | Intent launched  | github.com/augmentcode | Intent treats multi-agent development as a coordinated system: a Coordinator Agent breaks a 'living specificat | D2,D4,D5,D6,D7,D14 | med |
| [Amp (Amp Frontier Corporation, spun out of Sourcegraph)](https://ampcode.com) | proprietary ('SEE LICE | active | spin-out announc | Amp claims profitabili | Model-routed agent with subagents, Oracle reasoning mode, thread sharing, MCP, permission controls; CLI + VS C | D2,D15 | med |
| [Roo Code (dead) → Roomote cloud agent](https://github.com/RooCodeInc/Roo-Code) | Apache-2.0 (archived r | dead | repo archived 20 | 24.3k GitHub stars | Roo Code (VS Code extension, Cloud and Router services) shut down on 2026-05-15 with refunds of unused balance | D2,D10 | hig |
| [Continue.dev (acqui-hired by Cursor; product shut down)](https://github.com/continuedev/continue) | Apache-2.0 (repo now r | dead | acquisition anno | 35.8k GitHub stars | Continue offered VS Code/JetBrains extensions, a CLI and a hosted 'continuous AI' agent service. In June 2026  | D13 | hig |

#### Lane E · Observability, usage and multi-account tooling (38 candidates)

| Candidate | Licence | Status | Last activity | Popularity | Mechanism | Covers | Conf. |
|---|---|---|---|---|---|---|---|
| [claude-code-hooks-multi-agent-observability (disler)](https://github.com/disler/claude-code-hooks-multi-agent-observability) | unknown (no LICENSE fi | dormant | 2026-02-08 (last | 1.5k stars, 385 forks | PASSIVE. Claude Code hook scripts (Python/uv, all 12 hook events incl. SubagentStart/Stop, PermissionRequest,  | D11 | hig |
| [ccusage (ryoppippi)](https://github.com/ryoppippi/ccusage) | MIT | active | 2026-09-04 (comm | 18.4k stars, ~1,778 co | PASSIVE. Reads local JSONL from ~/.claude/projects (and 18 other agent CLIs); daily/weekly/monthly/session/5-h | D11 | hig |
| [Claude-Code-Usage-Monitor (Maciek-roboblog)](https://github.com/Maciek-roboblog/Claude-Code-Usage-Monitor) | MIT | active | 2026-06-27 (v4.0 | 8.7k stars | PASSIVE (read-only). Scans local JSONL session blocks; optional --statusline captures Claude Code's official ` | D8 | hig |
| [CCSeva (Iamshankhadeep)](https://github.com/Iamshankhadeep/ccseva) | MIT | active | 2026-08-03 (v2.0 | 806 stars | PASSIVE. Native Swift 6.1/SwiftUI NSStatusItem app (~3 MB; Electron build legacy). Parses ~/.claude/projects J | D8,D11 | hig |
| [claude-code-log (daaain)](https://github.com/daaain/claude-code-log) | MIT | active | 2026-08-31 (tag  | 1.2k stars, ~340 commi | PASSIVE. Python CLI converting ~/.claude/projects JSONL to HTML/Markdown; interactive TUI session browser with | D11 | hig |
| [claude-code-router (musistudio)](https://github.com/musistudio/claude-code-router) | MIT | active | 2026-09-01 (comm | 37.1k stars, ~891 comm | PROXY (steers API traffic, not sessions). One local endpoint for Claude Code/Codex/other CLIs; header/body con | D8,D15 | hig |
| [claude-swap (realiti4)](https://github.com/realiti4/claude-swap) | MIT | active | 2026-09-02 (comm | 2.3k stars | STEERS ACCOUNTS (opt-in `cswap auto`). Credential swap without logout; live TUI dashboard of every account's 5 | D8 | hig |
| [teamclaude (KarpelesLab)](https://github.com/KarpelesLab/teamclaude) | MIT | active | 2026-09-02 (comm | 286 stars | PROXY that STEERS ACCOUNTS. Node.js local proxy holding several accounts' OAuth tokens; per request it 'inject | D8 | hig |
| [claude-rotate (doxaras)](https://github.com/doxaras/claude-rotate) | MIT | active | 2026-09-04 (comm | 18 stars | PROXY that STEERS ACCOUNTS. Python single-process proxy, one config file, no DB. Consume-first rotation (spend | D8,D13 | hig |
| [llmux (2lab-ai)](https://github.com/2lab-ai/llmux) | MIT | active | 2026-09-01 (comm | 8 stars, ~373 commits | PROXY that STEERS ACCOUNTS/MODELS. Single Rust binary acting as daemon and TUI; backend groups Claude (subscri | D8,D10,D13 | med |
| [cux (inulute)](https://github.com/inulute/cux) | GPL-3.0-only | active | 2026-08-31 (comm | 79 stars | WRAPPER that STEERS ACCOUNTS. Go wrapper process around `claude`; Claude Code hooks write signal files to ~/.c | D8 | hig |
| [Claude Account Switcher (Symbioose)](https://github.com/Symbioose/claude-account-switcher) | MIT | active | 2026-05-19 (comm | 53 stars | STEERS ACCOUNTS (manual; auto opt-in). macOS 12+ menu bar app for Claude Code and Codex CLI; live 5-hour/7-day | D8 | hig |
| [ClaudeBar (tddworks)](https://github.com/tddworks/ClaudeBar) | MIT | active | 2026-09-04 (comm | 1.5k stars, ~969 commi | PASSIVE. macOS 15+ menu bar; polls provider CLIs/APIs for Claude, Codex, Gemini, Copilot, Antigravity, Z.ai, K | D8,D11 | hig |
| [usage (aqua5230)](https://github.com/aqua5230/usage) | AGPL-3.0-only | active | 2026-09-04 (comm | 307 stars | PASSIVE. macOS menu bar and Windows tray; Claude Code/Codex data read only from local log files (never uploade | D8,D11 | hig |
| [claude-status (gmr)](https://github.com/gmr/claude-status) | BSD-3-Clause | active | 2026-07-29 (comm | 59 stars | PASSIVE. Claude Code plugin hooks into session lifecycle events and writes a `.cstatus` file; app detects via  | D11 | hig |
| [claude-code-dashboard (Stargx)](https://github.com/Stargx/claude-code-dashboard) | MIT | dormant | 2026-03-09 (comm | 11 stars | PASSIVE. Node/Express + chokidar watches ~/.claude/projects JSONL, serves aggregated state to a single-file Re | D11 | hig |
| [claude-code-ui (KyleAMathews)](https://github.com/KyleAMathews/claude-code-ui) | unknown (no LICENSE fi | dormant | 2026-01-09 (comm | 414 stars | PASSIVE. Chokidar watches ~/.claude/projects; XState state machine classifies sessions into Working / Needs Ap | D11 | hig |
| [tmux-claude-session-manager (craftzdog)](https://github.com/craftzdog/tmux-claude-session-manager) | MIT | active | 2026-08-28 (comm | 378 stars | PASSIVE navigation. Runs each Claude Code in its own tmux session; `prefix+u` picker lists every running agent | D11,D14 | hig |
| [claude-dashboard (seunggabi)](https://github.com/seunggabi/claude-dashboard) | MIT | active | 2026-03-27 (comm | 37 stars | SEMI-ACTIVE (lifecycle only). Go/Bubble Tea TUI managing Claude Code sessions via tmux: table of sessions with | D11,D14 | hig |
| [claude-code-zellij-status (thoo)](https://github.com/thoo/claude-code-zellij-status) | MIT | dormant | 2026-01-12 (comm | 42 stars | PASSIVE. Hook script receives Claude Code events (PreToolUse/PostToolUse/Stop…) on stdin, maps them to 19 acti | D11 | hig |
| [tmux-claude (ethanpark374)](https://github.com/ethanpark374/tmux-claude) | MIT | dormant | 2026-03-20 (comm | 0 stars (negligible ad | PASSIVE. Reads ~/.claude/sessions/{pid}.json, project JSONL and `ps` (BFS through pane process trees) to show  | D11 | med |
| [claude-code-templates analytics (davila7)](https://github.com/davila7/claude-code-templates) | MIT | active | 2026-09-04 (comm | 30.5k stars | PASSIVE. `npx claude-code-templates --analytics` opens a real-time local dashboard with 'live state detection  | D10,D11 | med |
| [Claude Code native OpenTelemetry export (Anthropic)](https://code.claude.com/docs/en/monitoring-usage) | proprietary (Claude Co | active | 2026 (live docs; | n/a — built into Claud | PASSIVE export. CLAUDE_CODE_ENABLE_TELEMETRY=1 emits OTLP/Prometheus metrics (session.count, token.usage, cost | D11 | hig |
| [Claude Code Metrics (Prometheus) Grafana dashboard 25255 (ro](https://github.com/rockdarko/claude-code-metrics-prometheus) | MIT | active | 2026-05-22 (comm | 16 stars on source rep | PASSIVE. Grafana 11+ dashboard querying Anthropic's published OTel metric names via PromQL on Prometheus/Victo | D11 | med |
| [claude-code-otel (ColeMurray)](https://github.com/ColeMurray/claude-code-otel) | MIT | dormant | 2025-06-17 (comm | 494 stars | PASSIVE. Docker-compose OTel Collector (4317/4318) → Prometheus (:9090) + Loki (:3100) → Grafana (:3000) with  | D11 | hig |
| [claude_telemetry / 'claudia' wrapper (TechNickAI)](https://github.com/TechNickAI/claude_telemetry) | MIT | dormant | 2025-10-24 (comm | 31 stars | PASSIVE (wraps the process). `claudia` forwards all flags to the Claude SDK and uses UserPromptSubmit/PreToolU | D11 | hig |
| [Langfuse — Claude Code integration](https://github.com/orgs/langfuse/discussions/9088) | MIT (core) + proprieta | active | 2026-06-09 (main | 34.2k stars (langfuse/ | PASSIVE. Claude Code emits OTel logs/events, not traces; Langfuse added a Claude-Code-specific ingestion that  | D11 | med |
| [LiteLLM proxy (BerriAI) — budgets / virtual keys for Claude ](https://github.com/BerriAI/litellm) | open-source core (SPDX | active | 2026 (very activ | 58k+ stars | PROXY (steers API traffic). Claude Code is pointed at the proxy via ANTHROPIC_BASE_URL; virtual keys with max_ | D8,D11 | med |
| [Warp Agent Management Panel (Warp)](https://github.com/warpdotdev/Warp) | MIT (warpui_core/warpu | active | 2026 (repo activ | 64.8k stars | HUMAN-STEERED. Warp's client runs a built-in coding agent or bring-your-own CLI agents (Claude Code, Codex, Ge | D9,D11 | low |
| [Claude Code Agent View (`claude agents`) — native](https://code.claude.com/docs/en/agent-view) | proprietary (Claude Co | preview | research preview | n/a — built into Claud | HUMAN-STEERED with a supervisor daemon. A separate supervisor process runs background sessions (`claude --bg`, | D1,D9,D11,D14 | hig |
| [Claude Code VS Code extension — sessions list, status dots, ](https://code.claude.com/docs/en/vs-code) | proprietary (Claude Co | active | 2026 (docs refer | n/a — official extensi | HUMAN-STEERED. Activity Bar sessions list (AI titles, rename/archive, named collapsible groups saved per works | D8,D11,D14 | hig |
| [claude-devtools (matt1398)](https://github.com/matt1398/claude-devtools) | MIT | active | 2026-05-13 (comm | 3.9k stars | PASSIVE (post-hoc). Electron/Node app reading ~/.claude JSONL; reconstructs sessions with tool calls, thinking | D11 | hig |
| [claude-code-viewer (d-kimuson)](https://github.com/d-kimuson/claude-code-viewer) | MIT | active | 2026-08-18 (comm | 1.3k stars | STEERS (via CLI/SDK, not pty). Node/React web app over ~/.claude/projects JSONL with real-time session monitor | D1,D10,D11 | med |
| [claude-code-trace (delexw)](https://github.com/delexw/claude-code-trace) | MIT | active | 2026-09-02 (comm | 352 stars | PASSIVE. Rust/Tauri desktop (macOS/Linux/Windows), web, and Python Textual TUI over ~/.claude/projects JSONL;  | D11 | hig |
| [claude-code-transcripts (simonw)](https://github.com/simonw/claude-code-transcripts) | Apache-2.0 | dormant | 2026-02-12 (comm | 1.7k stars | PASSIVE. Converts local JSONL (or Claude web sessions via unofficial API — currently noted as broken) into pag | D11 | hig |
| [claude-code-notification (wyattjoh)](https://github.com/wyattjoh/claude-code-notification) | MIT | active | 2026-08-19 (comm | 96 stars | PASSIVE. Rust CLI installed as a Claude Code Notification hook; reads hook JSON on stdin, shows native notific | D11 | hig |
| [notifyme-claude (younann)](https://github.com/younann/notifyme-claude) | MIT | unknown | unknown (commit  | 1 star | PASSIVE, ONE-WAY. Claude Code plugin: on stop/waiting and on PreToolUse when auto-approve is off, sends a Slac | D10,D11 | med |
| [vscode-claude-sessions (kevin-ghfr)](https://github.com/kevin-ghfr/vscode-claude-sessions) | MIT | unknown | unknown (commit  | 1 star | SEMI-ACTIVE. Sidebar of Claude Code terminal sessions across projects; per-session sound+popup / popup / muted | D9,D11,D15 | med |

#### Lane F · Remote control, Slack and fleet consoles (27 candidates)

| Candidate | Licence | Status | Last activity | Popularity | Mechanism | Covers | Conf. |
|---|---|---|---|---|---|---|---|
| [Claude Code Remote Control (claude.ai/code + Claude iOS/Andr](https://code.claude.com/docs/en/remote-control) | proprietary | active | 2026-09 (docs re | First-party Anthropic  | Local `claude` registers with the Anthropic API over outbound HTTPS only and polls for work; web/mobile client | D10,D15,D9,D14 | hig |
| [Claude Code Channels (official Telegram / Discord / iMessage](https://code.claude.com/docs/en/channels) | Apache-2.0 (anthropics | preview | 2026-09 (docs cu | anthropics/claude-plug | A channel is an MCP server named in `claude --channels plugin:<name>@claude-plugins-official` that pushes `<\c | D10,D9,D2 | hig |
| [Claude Code in Slack (@Claude → Claude Code on the web) and ](https://code.claude.com/docs/en/slack) | proprietary | active | 2026-09 (docs cu | First-party Anthropic  | '@Claude' in a channel (not DMs) → intent detection → 'creates a Claude Code session on the web' (Anthropic cl | D10,D9,D14 | med |
| [Claude Code native fleet primitives: agent view + cross-sess](https://code.claude.com/docs/en/cross-session-messaging) | proprietary | preview | 2026-09 (agent v | First-party Claude Cod | Agent view (`claude agents`, `claude --bg`, `/fork`, `/bg`) is 'one screen for all your background sessions: w | D5,D9,D10,D14,D2 | hig |
| [Happy / Happy Coder (slopus/happy, incl. happy-cli, happy da](https://github.com/slopus/happy) | MIT | active | 2026-09-02 (late | 23.6k GitHub stars (mo | `happy` replaces `claude`/`codex` as a CLI wrapper (forwards `--claude-arg`/`--claude-env`; permission modes a | D10,D9,D13,D14 | hig |
| [Omnara (omnara-ai/omnara)](https://github.com/omnara-ai/omnara) | Apache-2.0 | active | 2026-08/09 (comm | 2.8k stars, 216 forks; | Original product (mirror README): `omnara` CLI wrapper monitors a Claude Code session and forwards activity to | D10,D9,D13,D14 | med |
| [Claude-Code-Remote (JessyTsui)](https://github.com/JessyTsui/Claude-Code-Remote) | MIT | dormant | 2025-12 (most re | 1.3k stars | Claude Code hooks fire on task completion (`node claude-hook-notify.js completed`) → notification to email (SM | D10,D1,D9,D11 | hig |
| [claude-remote (hoangvu12) — Discord mirror of a PTY-hosted C](https://github.com/hoangvu12/claude-remote) | MIT | dormant | 2026-05-06 (late | 17 stars | 'Spawns `claude.exe` in a PTY and runs a named pipe server alongside it'; a daemon watches the session JSONL a | D1,D10,D9 | med |
| [claude-code-slack-bot (mpociot) and the 'Slack bot on Claude](https://github.com/mpociot/claude-code-slack-bot) | MIT (mpociot); 106- re | dead | 2025-06-27 (mpoc | mpociot 179 stars; 106 | Slack Socket Mode (slack-bolt) bot; each DM/@mention/thread spawns or resumes a headless Claude Code SDK sessi | D2,D10 | hig |
| [CloudCLI / Claude Code UI (siteboon/claudecodeui)](https://github.com/siteboon/claudecodeui) | AGPL-3.0-or-later | active | 2026-08-18 (rele | 13.6k stars, 781 commi | Node web app (`npx @cloudcli-ai/cloudcli`, default :3001) that 'reads from and writes to the same `~/.claude`  | D10,D11,D13,D14,D15 | hig |
| [claude-code-webui (sugyan)](https://github.com/sugyan/claude-code-webui) | MIT | dead | Archived 2026-05 | 1.1k stars | Deno/Node backend spawns the Claude CLI as a subprocess and streams JSON responses to a React chat UI; project | D2,D10 | hig |
| [opencode web / opencode serve (sst/opencode)](https://github.com/sst/opencode) | MIT | active | 2026-09 (active  | 203.8k stars | TUI is a client of a local server: `opencode serve` runs a headless HTTP/OpenAPI server; `opencode web` 'start | D10,D13,D2 | med |
| [Harness Remote (giuliastro/harness-remote)](https://github.com/giuliastro/harness-remote) | Apache-2.0 | active | 2026-09-04 (late | 326 stars, 51 forks | 'Native-session control plane ... Run, resume and hand off coding sessions across your machines'; native sessi | D10,D14,D15,D13,D9 | med |
| [amux (mixpeek/amux)](https://github.com/mixpeek/amux) | MIT + Commons Clause ( | active | 2026 (recent com | 383 stars | Single Rust binary ('one Rust workspace, four crates': server, dashboard, CLI, domain) running as a service on | D3,D5,D9,D10,D13,D1,D6 | med |
| [agent-dashboard (bjornjee)](https://github.com/bjornjee/agent-dashboard) | MIT | active | 2026-07-08 (late | 21 stars, 533 commits | 'Control plane on top of `tmux capture-pane`': reads live pane content and parses agent transcripts to classif | D1,D3,D10,D9 | med |
| [claude-fleet (AmeanAsad)](https://github.com/AmeanAsad/claude-fleet) | MIT | active | 2026-07-07 (late | 6 stars, 215 commits | 'CLI + TUI + web dashboard for orchestrating long-running Claude Code instances on cloud VMs or local Docker c | D2,D10,D14,D9 | med |
| [AgentPulse (jstuart0/agentpulse)](https://github.com/jstuart0/agentpulse) | MIT | unknown | unknown (450 com | 16 stars | Installs Claude Code (and Codex CLI) HTTP hooks for ~16 events into `~/.claude/settings.json`; a local relay o | D11,D10,D9 | low |
| [claude-code-monitor (onikan27)](https://github.com/onikan27/claude-code-monitor) | MIT | unknown | unknown (147 com | 306 stars | Hook-based (`ccm setup` edits `~/.claude/settings.json`), 'file-based state management, no API server required | D10,D11,D1 | low |
| [Warp Oz (cloud agents, @Oz in Slack/Linear) + Warp Remote Co](https://docs.warp.dev/agent-platform/cloud-agents/integrations/slack) | proprietary (the Warp  | active | 2026 (Oz launche | Warp client repo 64.8k | Per search snippets (primary docs blocked): tagging @Oz in Slack or Linear, the Oz web app, API/SDK, or `oz ag | D10,D14,D9 | low |
| [Devin for Slack (Cognition)](https://docs.devin.ai/integrations/slack) | proprietary | active | 2026 (Slack Mark | Commercial; not publis | Per search snippets (docs.devin.ai, devin.ai, cognition.com all egress-blocked): tag @Devin in any channel or  | D10 | low |
| [Cursor Background Agents in Slack (@Cursor)](https://cursor.com/docs/integrations/slack) | proprietary | active | 2026 (docs curre | Commercial; Slack Mark | Per search snippets (cursor.com, forum.cursor.com and all secondary blogs egress-blocked): '@Cursor in any cha | D10 | low |
| [OpenAI Codex in Slack (@Codex → Codex cloud tasks)](https://developers.openai.com/codex/integrations/slack) | proprietary (Codex CLI | active | 2026-04 (openai/ | openai/codex 121.5k st | Per search snippets (openai.com/developers.openai.com blocked): 'tag @Codex in a Slack channel or thread and i | D10,D9 | low |
| [Conductor (conductor.build) + Conductor Cloud](https://www.conductor.build/docs) | proprietary | active | 2026-07-30 (Cond | Commercial ($22M raise | Per search snippets (conductor.build and all secondary pages egress-blocked): macOS app that 'runs Claude Code | D10,D14 | low |
| [Vibe Kanban (BloopAI/vibe-kanban)](https://github.com/BloopAI/vibe-kanban) | Apache-2.0 | dormant | 2026-04-24 (late | 28k stars, 2,070 commi | `npx vibe-kanban` local web UI: 'Create, prioritise, and assign issues on a kanban board'; each workspace give | D6,D14,D10 | med |
| [upterm (owenthereal/upterm) and tmate (tmate-io/tmate) — SSH](https://github.com/owenthereal/upterm) | upterm Apache-2.0; tma | active | upterm v0.24.0 2 | upterm 1.3k stars; tma | upterm: host runs an SSH server and opens 'a reverse SSH tunnel to a Upterm server (a.k.a. `uptermd`)'; client | D1,D10,D9,D13 | hig |
| [ttyd (tsl0922/ttyd) — web terminal (gotty/wetty class)](https://github.com/tsl0922/ttyd) | MIT | active | 2026-08-12 (late | 12.3k stars, 888 commi | 'Simple command-line tool for sharing terminal over the web' built on libuv + libwebsockets with an xterm.js ( | D1,D10,D9,D13 | hig |
| [Claudexor (razzant/claudexor) — adjacent lane, included for ](https://github.com/razzant/claudexor) | MIT | active | 2026 (recent com | 432 stars | 'Local-first control plane' for Claude Code, Codex, Cursor and OpenCode with typed interfaces; named credentia | D8,D14,D9,D13 | med |

## Appendix D — Deep-read matrix (22 candidates, verified)

F = full and autonomous where NOSTROMO's is autonomous · P = partial or human-in-loop · – = absent · ? = unknown. Dimensions: D1 pty control of interactive TUIs · D2 headless stream-json driver · D3 autonomous hang-taxonomy loop · D4 doctrine-driven picker adjudication · D5 cross-clone git coordination · D6 plan-driven operation + fleet memory · D7 periodic adversarial plan audit · D8 quota tracking + multi-account failover · D9 server-side injection guards + human hand-off · D10 two-way Slack / remote viewer / fleet console · D11 hook-fed observability UI · D12 box-resource governance · D13 local-first self-hosted, BYO subscription · D14 multi-repo slots / parallel instances · D15 remote session settings.

NOSTROMO itself (from the repo inventory): D1 F · D2 F · D3 F · D4 F · D5 P (git-push broadcast is spec-only) · D6 F · D7 F · D8 F · D9 F · D10 F · D11 F · D12 P (doctrine only) · D13 F · D14 F‡ (re-rated 2026-09-05; the per-slot port/DB registry is still plan) · D15 P.

| Project | Licence | Status | Supervisor | D1 | D2 | D3 | D4 | D5 | D6 | D7 | D8 | D9 | D10 | D11 | D12 | D13 | D14 | D15 | Effort to NOSTROMO parity (agent estimate) | Verifier reliability |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| [herdr (herdrdev/herdr, formerly ogulcancelik/herdr)](https://github.com/herdrdev/herdr) | Apache-2.0 (LICENSE at maste | active | human | F | – | P | – | P | – | – | P | P | P | P | – | P | F | P | Roughly 14–20 engineer-weeks to reach Nostromo's unattended-fleet beha | high |
| [Gas Town (gastown)](https://github.com/gastownhall/gastown (github.com/steveyegge/gastown redirects here)) | MIT (LICENSE file: "MIT Lice | dormant | ai+rules | P | P | P | P | F | F | P | P | P | P | F | P | P | F | P | Roughly 10–16 engineer-weeks to reach Nostromo's unattended-fleet beha | n/a |
| [amux (mixpeek/amux) — "The Agent Control Plane"](https://github.com/mixpeek/amux) | MIT License + Commons Clause | active | rules | F | – | P | P | P | P | P | P | P | P | F | P | F | P | P | Roughly 10–14 engineer-weeks for one strong Rust engineer who already  | high |
| [awslabs/cli-agent-orchestrator (CAO, "kay-oh")](https://github.com/awslabs/cli-agent-orchestrator) | Apache-2.0 (LICENSE file: "A | active | ai | F | – | P | – | P | P | P | – | P | P | P | – | P | P | P | Roughly 14–22 engineer-weeks on top of CAO to reach Nostromo's unatten | high |
| [Paperclip (paperclipai/paperclip)](https://github.com/paperclipai/paperclip) | MIT (LICENSE file: "MIT Lice | active | ai+rules | – | F | P | – | P | F | P | P | P | F | F | P | F | F | P | Roughly 15–20 engineer-weeks for one senior engineer already fluent in | high |
| [Agent Orchestrator (AO) — Untrivial-ai/agent-orchestrat](https://github.com/Untrivial-ai/agent-orchestrator) | Apache-2.0 (LICENSE file: "A | active | rules | P | F | P | – | P | P | P | P | P | P | P | P | P | F | P | Roughly 16–24 engineer-weeks for one senior Go engineer already fluent | medium |
| [Multica (multica-ai/multica)](https://github.com/multica-ai/multica) | "Multica License" = full Apa | active | rules | – | F | P | – | P | F | P | P | P | F | F | P | F | F | P | Roughly 14–18 engineer-weeks to reach Nostromo's unattended-fleet beha | high |
| [repomon + repomind (AliHamzaAzam/repomon)](https://github.com/AliHamzaAzam/repomon) | Apache-2.0 (LICENSE = Apache | active | ai+rules | F | – | P | – | P | P | P | P | P | P | P | P | F | F | P | Roughly 12–18 engineer-weeks for one strong Rust+Claude-Code engineer  | high |
| [OpenAI Symphony (spec + Elixir reference implementation](https://github.com/openai/symphony) | Apache-2.0 (LICENSE file is  | preview | rules | – | P | P | – | – | P | – | P | – | P | P | – | P | P | P | Roughly 25–35 engineer-weeks to reach Nostromo's unattended-fleet beha | high |
| [Claude Code Agent Farm (claude_code_agent_farm) — with ](https://github.com/Dicklesworthstone/claude_code_agent_farm) | "MIT License (with OpenAI/An | dormant | rules | P | – | P | – | P | P | – | – | – | – | P | – | P | P | – | Roughly 20–30 engineer-weeks, i | n/a |
| [claude-swap (cswap) — with teamclaude and Claudexor as ](https://github.com/realiti4/claude-swap) | MIT ("Copyright (c) 2026 Onu | active | rules | – | – | P | – | – | – | – | F | – | – | P | – | P | P | – | Roughly 22-30 engineer-weeks for one strong Rust/Flutter/agent-prompti | high |
| [oh-my-claudecode (OMC; npm package oh-my-claude-sisyphu](https://github.com/Yeachan-Heo/oh-my-claudecode) | MIT (LICENSE: "Copyright (c) | active | ai+rules | P | – | P | P | P | P | P | P | P | P | P | – | P | P | P | Roughly 25-35 engineer-weeks to reach Nostromo's unattended-fleet beha | high |
| [Paseo (getpaseo/paseo)](https://github.com/getpaseo/paseo) | Apache-2.0 (LICENSE: "Copyri | active | human | P | F | P | – | P | P | – | P | P | F | P | – | F | F | P | Roughly 8-14 engineer-weeks to reach Nostromo-equivalent unattended-fl | high |
| [Harness Remote (giuliastro/harness-remote) — plus brief](https://github.com/giuliastro/harness-remote) | Apache-2.0 (LICENSE file, Ap | active | human | – | P | – | – | – | – | – | – | P | P | P | – | P | P | P | Roughly 26–34 engineer-weeks for one senior engineer already fluent in | high |
| [Claude Code first-party fleet surfaces (v2.1.260): Agen](https://github.com/anthropics/claude-code (docs: https://code.claude.com/docs/en/)) | Proprietary. LICENSE.md is a | active | human | P | P | P | – | P | P | P | P | P | P | P | P | P | P | P | Roughly 14–22 engineer-weeks to reach Nostromo's unattended-fleet beha | high |
| [Anthropic terms & Claude Code legal/auth policy as they](https://code.claude.com/docs/en/legal-and-compliance) | Proprietary. anthropics/clau | active | none | P | P | P | – | – | – | – | – | – | – | – | – | P | P | – | Roughly 2–4 engineer-weeks of Nostromo changes to bring it inside the  | medium |
| [Gas City (gastownhall/gascity)](https://github.com/gastownhall/gascity) | MIT ("Copyright (c) 2026 Gas | active | rules | P | P | P | – | P | P | P | P | P | F | P | P | F | F | P | Roughly 12-16 engineer-weeks to reach Nostromo's unattended-fleet beha | high |
| [agent-deck](https://github.com/asheshgoplani/agent-deck) | MIT (LICENSE: "Copyright (c) | active | ai+rules | P | – | P | P | P | P | – | P | P | F | P | P | F | F | P | Roughly 10-16 engineer-weeks to reach Nostromo's unattended-fleet beha | n/a |
| [Omnigent (omnigent-ai/omnigent)](https://github.com/omnigent-ai/omnigent) | Apache-2.0 (LICENSE file: "A | active | ai+rules | F | F | P | P | P | P | P | P | P | F | P | P | F | F | P | Roughly 11–17 engineer-weeks to reach Nostromo's unattended-fleet beha | n/a |
| [Orca (stablyai/orca) — with cmux and Superset cross-che](https://github.com/stablyai/orca) | MIT (LICENSE: "MIT License", | active | ai+rules | F | P | P | – | P | P | – | P | P | F | P | P | F | F | P | Roughly 12–18 engineer-weeks to reach Nostromo's unattended-fleet beha | n/a |
| [no_human (no-human-ai/no_human)](https://github.com/no-human-ai/no_human) | MIT (LICENSE: "Copyright (c) | active | ai+rules | – | F | P | P | – | P | P | P | – | P | P | – | P | P | P | Roughly 14–18 engineer-weeks, i | n/a |
| [cc-switch (CC Switch) — with brief notes on sub2api and](https://github.com/farion1231/cc-switch) | MIT (LICENSE: "MIT License / | active | none | – | – | – | – | – | – | – | P | – | – | P | – | P | – | P | Roughly 25-35 engineer-weeks — i | n/a |

### D2 — Per-candidate deep-read digests (with adversarial verification)

#### herdr (herdrdev/herdr, formerly ogulcancelik/herdr)

- **URL:** https://github.com/herdrdev/herdr
- **Licence:** Apache-2.0 (LICENSE at master is the Apache 2.0 text; CHANGELOG [0.8.0] 2026-08-03: "Relicensed Herdr from AGPL-3.0-or-later to Apache-2.0." — releases before 2026-08-03 were AGPL-3.0-or-later)
- **Status / last activity:** active — Last commit 2026-09-04 ("fix: persist Codex resume sessions at launch (#3617)", author Pimpmuckl; 'Commits on Sep 4, 2026' header on /commits/master). Latest stable release v0.8.2 tagged 2026-08-19; l
- **Popularity:** 35.3k GitHub stars, 2.6k forks, 101 watchers, 235 open issues / 31 open PRs, 1,523 commits (2026-09-04). YC page (via search snippet): 25k stars and 340k downloads four months after launch; plugin mar
- **Supervisor:** human
- **Drives Claude Code:** Yes, interactive Claude Code only. Runs the stock `claude` binary in a herdr pane (`herdr agent start --kind claude -- <args>`); detected via screen manifest (not hooks) with a "session" integration for native resume; CHANGELOG fixes "Claude Code confirmation prompts using Enter to confirm · Esc to cancel now report blocked instead of idle (#2268)" and "stop treating claude background shells as wo
- **BYO subscription:** Yes — herdr does not wrap or proxy the model; it runs your installed CLI with its native login (Claude Max/Pro or API key). Ecosystem plugin iamhouser/herdr-claude-usage-multi reads 5h/weekly usage per CLAUDE_CONFIG_DIR from Anthropic's OAuth usage endpoint using Claude Code's own stored credentials
- **What it is:** A 5-month-old, YC-backed, Apache-2.0 Rust "agent multiplexer" — tmux rebuilt for coding agents. A persistent background server owns the PTY of every agent (Claude Code, Codex, Gemini, Cursor, 15+ others), a thin TUI client attaches locally or over SSH, and each pane is continuously classified idle / working / blocked / done / unknown via process detection plus remotely-updated screen manifests (lifecycle hooks where an agent provides them). Scripts and agents drive it through an NDJSON JSON-RPC Unix socket / CLI (read screens, send text/keys, atomic prompt+wait, subscribe to pane.agent_status_changed) and an unsandboxed plugin marketplace of 500+ community add-ons. It is a runtime and contro
- **Mechanism:** herdr is a Rust (ratatui/crossterm/tokio, vendored libghostty-vt) "agent multiplexer": a persistent background SERVER owns every PTY; a thin client (TUI) attaches/detaches (ctrl+b q), survives lid-close/reboot with session-shape restore and native agent session restore (Claude `--resume` by id/path), and can attach to a remote server as an SSH thin client (`herdr --remote <host>`, Linux/macOS hosts only). Per pane it computes ONE "status authority": foreground-process detection (Linux process-group scans) selects an agent; for agents with lifecycle hooks (Pi, OMP) the hook integration is authoritative; for everything else — INCLUDING Claude Code — a remotely auto-updated TOML "screen manifest" is evaluated against the live bottom-buffer snapshot. Status enum is only idle / working / blocked / done / unknown ("done" = idle-and-not-yet-viewed); blocked is deliberately strict ("only when th
- **Performance evidence:** Vendor micro-benchmark only: herdr.dev blog "Ten agents, three clients, 95% less CPU" (Herdr 0.8.0; herdr.dev egress-blocked here — via search snippet + x.com/herdrdev/status/2084361182983463205): with ten agents producing background output and three attached clients, Linux server+client CPU fell from 9.450% to 0.667%, measured 0.7.5 vs master on Linux and macOS machines in fixed 86×47 terminals. 
- **Maturity / risk:** 5 months old (v0.1.0 2026-03-27), 0.x with ~weekly releases; now a YC-backed company (founder Can Celik / ogulcancelik, 1 employee per YC page; 4 commit authors incl. akbash-bot/kangal-bot). Relicensed AGPL-3.0→Apache-2.0 on 2026-08-03 with a public "the runtime stays open" pledge — implies paid layers (cloud/remote/team) later. Reliability is the main risk for unattended fleets: p1 issues opened 2026-09-04 (#3626 macOS launchd infinite respawn loop; #3621 syscall growth forcing a server restart
- **Gap to NOSTROMO:** An autonomous /tick supervisor loop: none in core — needs a controller (LLM session or daemon) that polls/subscribes, classifies and ACTS every cycle instead of; Hang taxonomy beyond idle/working/blocked/done/unknown: context-full, rate-limit stall, 5h/weekly usage cap, buffered-but-unsubmitted text, phantom prompt-sugge; Answering worker questions/pickers autonomously with doctrine (attack-large-work, no-shortcuts, two-strike, pick-recommended) — herdr's official skill forbids a; Headless stream-json worker driver with a turn-state machine (herdr and CAO are pty/interactive only); Server-side injection guards: controller-role refusal, hard pause, 60 s user-active window after a human keystroke, ready gate — plus bearer-token auth and a pe; Plan-driven operation: single MASTER_PLAN as definition of work, ORCHESTRATOR_STATUS fleet memory, per-tick JSONL decision log, stop-when-plan-complete oracle
- **Effort to close gap (agent estimate):** Roughly 14–20 engineer-weeks to reach Nostromo's unattended-fleet behaviour on top of herdr, ~6–8 weeks for a usable MVP. Reasoning: herdr already supplies the hardest substrate Nostromo built in broker/ + term/ (pty ownership, screen/scrollback reads, keystroke injection, structured state events, persistence, remote attach, worktrees) and does it more robustly, so the work is almost entirely the 
- **Unique advantages over NOSTROMO:** Multi-harness: detects and drives 15+ coding agents (Claude Code, Codex, Gemini, Cursor, Copilot, OpenCode, Grok, Pi, Kiro …) with per-agent TOML detection mani; Structured, event-driven state: events.subscribe on pane.agent_status_changed, server-owned agent.wait with occupant pinning, atomic agent.prompt with `agent_bl; Persistence model: background server survives client detach, lid-close and reboot with session-shape restore and native agent session resume; Nostromo's term re; Adoption and ecosystem: 35.3k stars / 2.6k forks, YC-backed, 500+ community plugins (notification bridges, usage gauges, nudgers, orchestrator skills) and an of; First-class remote/SSH thin client (`herdr --remote`, Windows client), named sessions and worktree.create/open/remove API for isolated clones
- **Adversarial verification:** reliability=high. [CONFIRMED] The canonical repo is https://github.com/herdrdev/herdr (redirect target of ogulcancelik/herdr), showing 35.3k stars, 2.6k forks, 1,523 comm [CONFIRMED] Licence is Apache-2.0 since v0.8.0 (CHANGELOG 2026-08-03: 'Relicensed Herdr from AGPL-3.0-or-later to Apache-2.0'); the repo LICENSE file at [CONFIRMED] Last commit is dated Sep 4, 2026 ('fix: persist Codex resume sessions at launch (#3617)'); latest stable release v0.8.2 is 2026-08-19; the f [CONFIRMED] herdr core has no autonomous supervisor: status enum is only idle/working/blocked/done/unknown, there is no auto-approve/auto-continue, and  [CONFIRMED] Claude Code is detected via screen manifest (not lifecycle hooks) and blocked detection is strict — the agents doc states unusual new prompt [CORRECTED] awslabs/cli-agent-orchestrator's herdr backend (added 2026-06-07, labelled 'experimental') subscribes to pane.agent_status_changed to delive → Date + label confirmed: PR #271 'feat(herdr): add herdr terminal backend with event-driven inbox delivery' by anilkmr-a2z merged June 7, 2026 (commit 7a7d1e1 under 'Commits on Jun 7, 2026'); docs/herdr.md table row 'Matu

#### Gas Town (gastown)

- **URL:** https://github.com/gastownhall/gastown (github.com/steveyegge/gastown redirects here)
- **Licence:** MIT (LICENSE file: "MIT License / Copyright (c) 2025 Steve Yegge")
- **Status / last activity:** dormant — Last commit to main 2026-07-23 (PR #4568 merged same day); GitHub `?since=2026-08-01` shows zero commits and no branch is newer than Jul 23. Last release v1.2.1 on 2026-06-06 with 304 unreleased commi
- **Popularity:** 17.9k stars, 1.7k forks, 102 watchers, 7,770 commits, 1,632 merged PRs, 345 open issues, 104 open PRs (2026-09-04); Yegge claimed 450 unique contributors by v1.0 (Apr 2026); hosted variant "Gas Town b
- **Supervisor:** ai+rules
- **Drives Claude Code:** Yes — Claude Code is the default runtime and the primary target. Gas Town launches interactive `claude` sessions in tmux (reviews report `--dangerously-skip-permissions` on by default; PR #4795 shows it also has to click through the trust dialog), uses `--resume`, and injects Claude hooks via `--settings <path>`. Codex, Gemini, Copilot, Cursor, Kiro and preset aliases (auggie, amp, opencode, pi, o
- **BYO subscription:** Yes — built around the operator's own Claude Max/Pro/Team subscriptions (and other vendors' CLIs). Built-in multi-account support: `gt account add|list|default|switch|status` stores accounts in `accounts.json` at the town root with per-account `CLAUDE_CONFIG_DIR` dirs under `~/.claude-accounts/<hand
- **What it is:** Gas Town is Steve Yegge's MIT-licensed Go "multi-agent workspace manager" (released Jan 1 2026) that runs a town of 20–50 coding agents — a Mayor coordinator, ephemeral polecat workers, a per-rig Witness, a Deacon patrol daemon, Dogs, and a Refinery merge queue — as interactive Claude Code (or Codex/Gemini/Copilot/Cursor/Kiro) sessions in tmux, coordinated through the Beads git/Dolt-backed issue ledger so work survives crashes and restarts. Supervision is a daemon-heartbeat watchdog chain in which AI agents (Witness/Deacon) nudge, hand off, respawn or escalate stuck workers under the GUPP rule ("if there is work on your hook, you must run it"). Development stopped on 2026-07-23; the maintain
- **Mechanism:** Go CLI `gt` + Go daemon + Dolt SQL server + the Beads (`bd`) git/Dolt-backed issue ledger. Every role (Mayor, Deacon, Witness, Refinery, polecats, crew) is an INTERACTIVE Claude Code (or Codex/Gemini/Copilot/Cursor/Kiro…) session inside a tmux session. The daemon and the AI patrol agents drive sessions with `tmux send-keys` (`gt nudge`, with queue and wait-idle non-destructive modes and a background poller) and read them with `capture-pane` (`gt peek`; the quota scanner reads the bottom 20 of 30 captured lines). Readiness is detected from a per-runtime `ready_prompt_prefix` or a fixed delay; the docs admit Tier-0 send-keys is "timing-sensitive and has no delivery confirmation". Claude lifecycle hooks (SessionStart/PreCompact/UserPromptSubmit/Stop, passed via `--settings`) run `gt prime --hook` / `gt mail check --inject` so a restarted session recovers its position from beads ("the beads 
- **Performance evidence:** No controlled benchmarks. Self-reported/secondary figures: Yegge's v1.0 post (Apr 2026, via codex.danielvaughan.com and others — primary Medium/yegge.ai pages were egress-blocked) claims the gastown repo itself had 2,400 PRs submitted / 1,500 merged / 450 unique contributors, largely produced by Gas Town fleets; GitHub now shows 1,632 merged PRs and 7,770 commits. Yegge describes running 20–30 pol
- **Maturity / risk:** Labelled production (v1.0.0 Apr 3 2026, v1.2.1 Jun 6 2026) but the creator has publicly abandoned it: in the Aug 2026 essay "The Shape of Things to Come, Part 1" Yegge wrote that Gas Town "fell apart at the seams with Opus 4.7" and "effectively burned down" (Opus's "just two more things" tic kept it fiddling with Gas Town instead of converging), and he now runs a closed-source harness (Wheelhouse). Official direction since Apr 24 2026 is Gas City (gastownhall/gascity, MIT, GA, 1.2k stars, built 
- **Gap to NOSTROMO:** Tight hang detection: Gas Town's thresholds are 30 min (hung session, GUPP) vs Nostromo's ~6-min busy-stuck three-stage handler; you would have to add screen-di; Question/picker answering: Witness only nudges or escalates; there is no doctrine engine that reads an AskUserQuestion/option list and answers it (attack-large-; Control-key and buffer handling: no `gt` API for C-c/Esc/Enter, no detection of buffered-but-unsubmitted text or prompt-suggestion phantoms, no provenance/audit; Server-side injection guards: no user-active window after a human keystroke, no controller-role refusal, no ready-gate precedence; humans attach raw tmux with n; Quota governance depth: no per-account 5h/weekly utilization via the OAuth usage endpoint, no reset countdowns, no auto-resume after reset (#1066 open); quota_d; Two-way Slack: escalation is one-way webhook/email/SMS; no mirror/ask/plan channels, no inbound plan adoption, no inter-instance bus.
- **Effort to close gap (agent estimate):** Roughly 10–16 engineer-weeks to reach Nostromo's unattended-fleet behaviour on top of Gas Town, assuming Go fluency: ~2 wks for a fast liveness layer (screen-diff/token-count signals, 6-min stuck stages, control keys, buffer/phantom detection) inside the daemon; ~2–3 wks for a controller-side adjudication engine (picker parsing + doctrine rules + provenance audit); ~1–2 wks for injection guards (u
- **Unique advantages over NOSTROMO:** Open source under MIT with a large community (17.9k stars, 1.7k forks, 1,632 merged PRs) and press coverage; Nostromo is private.; Structured, durable, versioned work ledger (Beads on Dolt/git) with crash-recoverable per-agent hooks and session-per-step lifecycle — a far richer state model ; Refinery merge queue (Bors-style batch-then-bisect) eliminates the cross-clone collision class structurally instead of detecting collisions after the fact.; Multi-harness: Claude Code, Codex, Gemini, Copilot, Cursor, Kiro and more via presets, with model-aware routing of steps to the cheapest capable session.; Built-in multi-account switching (`gt account`, CLAUDE_CONFIG_DIR isolation) and quota_dog credential rotation shipped in March 2026.

#### amux (mixpeek/amux) — "The Agent Control Plane"

- **URL:** https://github.com/mixpeek/amux
- **Licence:** MIT License + Commons Clause Condition v1.0 (LICENSE file; copyright Ethan Steininger, 2025). The Commons Clause removes the right to "Sell the Software" — i.e. to provide to third parties, for a fee,
- **Status / last activity:** active — Latest commit 2026-09-04 (the /commits/main page shows 34 commits all under "Commits on Sep 4, 2026", e.g. "fix(messages): the duplicate detector read on one connection and wrote on another", "fix(sta
- **Popularity:** n/a
- **Supervisor:** rules
- **Drives Claude Code:** Yes, first-class. It spawns the interactive `claude` TUI in tmux (`claude --model sonnet --continue`, `--dangerously-skip-permissions` in YOLO mode), installs five Claude Code lifecycle hooks into ~/.claude/settings.json for self-reported status (install.sh → install-claude-status-hooks.py), scrapes Claude-specific TUI markers ("esc to interrupt", "Resume from summary", "1. Stop and wait for limit
- **BYO subscription:** Yes. Self-hosted amux runs whatever `claude` login the box already has (Max/Pro or API key) and surfaces that account's 5-hour/weekly/per-model limits via GET /api/usage ("returning Anthropic's response verbatim"). The optional amux Cloud tier ($20/month, 7-day trial per amux.io/pricing search snipp
- **Mechanism:** Single Rust workspace (axum server on HTTPS :8824 with embedded SPA dashboard, SQLite event journal, `amux-core` types, `amux-cli`, plus a bash `amux` CLI). Every worker is an INTERACTIVE agent CLI (Claude Code, Codex, Gemini CLI, OpenCode, Ollama-via-codex) running inside a tmux session (or optionally herdr). Claude is launched as `claude --model sonnet --continue [CC_FLAGS]` with `--dangerously-skip-permissions` for "YOLO" mode. State comes from three tiers, highest first: (1) Claude Code hooks installed into ~/.claude/settings.json by install.sh ("prompt -> active, tool -> heartbeat, stop -> idle, subagent start/stop") POSTing to a report endpoint; (2) native backend reports (herdr, pane_dead); (3) a pure-function terminal scraper (`backend/adapter.rs` TerminalAdapter) that classifies `tmux capture-pane` text per provider into working / idle / waiting (resume dialog, "enter to select"
- **Performance evidence:** No third-party benchmarks, case studies or user counts published. Self-reported data points: docs/perf-baseline.json (measured 2026-08-22, release build against a live DB copy): dashboard 8 ms, /health 7 ms, /workers 7 ms, board 215 ms (violates 200 ms target), board-full 271 ms, RSS 310 MB (violates 280 MB target), default board payload 7.1 MB — two open perf regressions (AMUX-3491/3488). A code 
- **Maturity / risk:** Early and volatile. Effectively a single maintainer (all visible commits by esteininger, many co-authored with Claude) shipping 34 commits in one day; the Rust runtime only became the sole server on 2026-08-09, so it has weeks of production history. Very large monolithic files (api/session_verbs.rs 24,213 lines / 1.12 MB; runtime_jobs/autofix.rs 14,082 lines) that GitHub's blob view cannot even render. The maintainer's own frustrations.md catalogues the failure classes that matter for unattended
- **Gap to NOSTROMO:** A model-in-the-loop fast supervisor: a 10-minute LLM tick that reads every pane and ACTS on the full hang taxonomy (busy-stuck, drifting, context-full, permissi; Autonomous adjudication of worker questions/pickers/permission prompts with encoded doctrine (attack-large-work, no-shortcuts, two-strike reframe, pick-recommen; Automatic crash recovery with respawn + replay of the last briefing — the Rust runtime marks DB-running/backend-missing sessions 'interrupted' and does not rede; Headless worker driving (`claude -p` stream-json) with a turn-state machine — absent.; Cross-clone coordination: file-level collision detection across clones sharing a git remote, git-push 'pull now' broadcast, per-pane bus queue/ack semantics — o; Quota governance beyond one account: Claude Max multi-account credential hot-swap/failover — amux only waits for reset (and pauses background work at 70 %).
- **Effort to close gap (agent estimate):** Roughly 10–14 engineer-weeks for one strong Rust engineer who already knows Claude Code's TUI, assuming amux's board/messaging/usage plumbing is reused as-is: LLM fast-tick supervisor with full hang taxonomy + doctrine-driven picker/permission adjudication and a decision log (3–4 wks — the hardest part, and it cuts against amux's ethos so it would live as a separate lane/service); crash respawn + 
- **Unique advantages over NOSTROMO:** Multi-harness by design: Claude Code, Codex CLI, Gemini CLI, OpenCode and Ollama (via `codex --oss`) with per-provider scrapers, an immutable capability registr; Structured, transactional work state: SQLite board with compare-and-swap claims, leases, attempt ledger, done-vs-verified gates, and an event-sourced worker mod; Self-reported status via installed Claude Code hooks (prompt/tool/stop/subagent) that outrank terminal scraping, reducing dependence on screen heuristics.; Best-in-class remote/mobile surface: native iOS app with Web Push, PWA, two-way Telegram with @lane routing, iMessage/Twilio/Gmail owner alerts, Tailscale/tunne; Cost and quota telemetry built in: per-turn token/USD ledger from Claude transcripts attributed by trigger (user/schedule/peer/pickup), Anthropic-native 5h/week
- **Adversarial verification:** reliability=high. [CONFIRMED] The LICENSE file is MIT plus the Commons Clause Condition v1.0 (copyright Ethan Steininger, 2025), which withholds the right to 'Sell the So [CORRECTED] The repository's latest commits are dated 2026-09-04 (34 commits that day on /commits/main), the history starts 2026-02-17/18, and the Pytho → Dates confirmed from a git clone: HEAD ad47d39 'feat(cloud-autofix): truncate logs preventively…' is 2026-09-04 12:04:52 -0400; the first commit cac6e283 'Initial commit: cc session manager with PWA offline support' is 2 [CONFIRMED] The repo showed 383 stars and 46 forks on 2026-09-04. [CONFIRMED] The server auto-answers exactly two Claude Code prompts — the rate-limit menu (option 1 'Stop and wait for limit to reset', reset time parse [CORRECTED] The shipped supervisory loop contains no LLM call: runtime_jobs (board_drive, ghost_rescue, autofix, context_health, token_ledger) and orche → The first two parts hold: no Command::new('claude')/Anthropic call exists in crates/amux-server/src/runtime_jobs/*.rs or orchestrator/runtime.rs (orchestrator/verify.rs only runs `sh` for verification commands); autofix. [CONFIRMED] In the Rust runtime, a crashed/missing session is marked 'interrupted' by reconcile_on_startup and no message is replayed; context_health on [CONFIRMED] Quota handling reads Anthropic's native 5-hour/weekly/per-model limits via GET /api/usage and pauses background work at 70 % usage, but ther

#### awslabs/cli-agent-orchestrator (CAO, "kay-oh")

- **URL:** https://github.com/awslabs/cli-agent-orchestrator
- **Licence:** Apache-2.0 (LICENSE file: "Apache License, Version 2.0, January 2004"; README badge Apache-2.0)
- **Status / last activity:** active — Commits on Sep 4, 2026 ("feat(ops-mcp): forward env_vars when launching sessions (#729)", "fix(deps): raise the fast-uri and qs overrides… (#730)"), 395 commits total; issues filed Sep 4, 2026 (#735-#
- **Popularity:** ~1.2k GitHub stars (rounded display, 2026-09-04; an earlier search snippet recorded 841), 254 forks, 4 watchers, 92 open issues, 48 open PRs, 395 commits, 10 releases; PyPI package `cli-agent-orchestr
- **Supervisor:** ai
- **Drives Claude Code:** Yes — first-class `claude_code` provider (docs/claude-code.md, providers/claude_code.py): builds `claude --dangerously-skip-permissions` (or `--permission-mode default|acceptEdits|plan|auto|bypassPermissions`), `--append-system-prompt-file`, `--mcp-config`, `--model`, `--effort` (from `claudeConfig.effort`), `--agent <native>` for Claude Code's own agent store, `--disallowedTools` for role restric
- **BYO subscription:** Yes. README: "The agents remain full CLI processes with their native authentication and capabilities"; docs/claude-code.md: "Authentication for Claude Code" via "Anthropic API Key or Claude Subscription" (ANTHROPIC_API_KEY optional). CAO never holds Anthropic credentials — each spawned `claude` uses
- **What it is:** A local Python (FastAPI + SQLite) "cao-server" plus stdio MCP servers that launch AI coding CLIs (12 providers: Kiro, Claude Code, Codex, Antigravity, Hermes, Kimi, MiniMax, Copilot, OpenCode, OMP, Cursor, Grok Build) in isolated tmux windows (or experimental herdr panes), infer each terminal's status (IDLE / PROCESSING / COMPLETED / WAITING_USER_ANSWER / ERROR) from pipe-pane output via per-provider regexes (or herdr socket events), and give an LLM "supervisor" session three MCP tools — handoff (blocking), assign (async + callback), send_message (persisted inbox) — to delegate to specialist worker agents. Adds cron-scheduled flows, a deterministic script-tier `cao workflow` engine with dura
- **Mechanism:** cao-server (default 127.0.0.1:9889, state in ~/.aws/cli-agent-orchestrator incl. SQLite) creates one tmux session per CAO session and one 220x50 tmux window per agent terminal, launching the provider CLI. For Claude Code: `claude --dangerously-skip-permissions --append-system-prompt-file ~/.cao/tmp/<tid>.prompt --mcp-config <tid>.mcp.json [--model] [--effort] [--agent]` (or `--permission-mode <x>`; the bypass flag is omitted under root), it pre-writes the bypass setting into ~/.claude/settings.json, unsets CLAUDE* env to defeat nested-session detection, then `_handle_startup_prompts()` auto-dismisses the bypass (Down+Enter), workspace-trust (Enter) and model-upgrade (Esc) dialogs and waits (provider_init_timeout 60s) for IDLE/COMPLETED/WAITING_USER_ANSWER. Every pane is `pipe-pane -o`'d into a per-terminal FIFO; a daemon thread reads 4KB chunks, coalesces 50ms, publishes `terminal.{id}.o
- **Performance evidence:** None published. No benchmarks, throughput, fleet sizes, time-saved or user counts in the README, docs, releases or the launch announcement snippets; issue #689 (2026-08-27) confirms CAO records no token/usage data, so no cost figures exist either. Adoption proxies only: ~1.2k stars / 254 forks / 92 open issues / 48 open PRs (repo page 2026-09-04; an earlier search snippet recorded 841 stars), 10 G
- **Maturity / risk:** Maturity: v2.5.0 (2026-08-28), 10 releases since v2.0.0 (2026-03-26), near-daily commits by many contributors, dependabot + security scanning, release automation, a fixed GHSA (path traversal, GHSA-6m35-gcf5-xm75), CSRF/origin middleware, Docusaurus docs, PyPI distribution; under awslabs (experimental tier, not aws/). Risk: (1) the status AND result channels are pane-scraping regexes over a FIFO — open bugs #728 (handoff result truncated/dropped then terminal torn down, 'the only remaining copy 
- **Gap to NOSTROMO:** A supervisor tick loop that ACTS: periodic read of every worker screen, classification beyond the 5 statuses (busy-stuck, drifting, context-full, rate-limit sta; Question/picker adjudication: expose answer_user_prompt / option selection to the supervisor and encode doctrine (attack-large-work, no-shortcuts, two-strike re; Context-full handling (/compact + resume), rate-limit-throttle resubmit, and usage-cap detection with re-kick after reset — none exist in the provider, status m; Quota governance: per-account Claude Max 5h/weekly tracking, reset countdowns and credential hot-swap failover — CAO has no usage tracking at all (#689).; Human hand-off guards: a user-active window after human keystrokes, controller-role injection refusal, per-pane pause — inbox_service cannot distinguish a human; Cross-clone git coordination: file-level collision detection across clones sharing a remote, git-push 'pull now' broadcast, bus ack/queue visibility — CAO offer
- **Effort to close gap (agent estimate):** Roughly 14–22 engineer-weeks on top of CAO to reach Nostromo's unattended-fleet behaviour, keeping CAO's tmux/FIFO substrate and MCP tools: (a) supervisor tick loop + hang taxonomy + same-tick recovery incl. context-full /compact, rate-limit resubmit and cap-reset re-kick — 4–6 wks, because every new class needs new Claude Code screen regexes (the repo shows the churn cost: Codex 0.144→0.153, #405
- **Unique advantages over NOSTROMO:** Multi-harness: 12 providers (Claude Code, Codex, Kiro, Copilot, Cursor, Kimi, MiniMax, OpenCode, OMP, Grok Build, Hermes, Antigravity) each with its own launch/; Public Apache-2.0 project under awslabs with ~1.2k stars, 254 forks, PyPI releases, dependabot/security scanning, a GHSA process, docs site and a stream of exte; Structured, typed state instead of screen reads for the supervisor: SQLite sessions/terminals/inbox with PENDING/DELIVERED/FAILED, HTTP API, MCP tool results (h; Event-driven substrate options: pipe-pane FIFO → in-process event bus with 50ms coalescing, and an experimental herdr backend (Rust, ~35k-star project) that emi; Worktree-isolated delegation (use_worktree on handoff/assign) that removes same-branch/same-file races by construction, plus per-handoff working_directory with 
- **Adversarial verification:** reliability=high. [CONFIRMED] 1. The repository is licensed Apache License 2.0 (LICENSE file; README badge). [CONFIRMED] 2. Last activity: commits on Sep 4, 2026 (#729 'forward env_vars when launching sessions', #730 deps), 395 commits; latest release v2.5.0 pu [CONFIRMED] 3. Popularity as of 2026-09-04: ~1.2k stars, 254 forks, 4 watchers, 92 open issues, 48 open PRs; GitHub API exact count unreachable through  [CONFIRMED] 4. Handoff semantics (services/agent_step.py): poll every 1.0s, default timeout 600s, exit on COMPLETED or on IDLE only after observed worki [CORRECTED] 5. Inbox delivery is gated on IDLE/COMPLETED (immediate attempt + 5s PollingObserver + 30s reconciliation sweep with 30s grace; CAO_EAGER_IN → Gate and constants confirmed: inbox_service.py l.116 `if status not in (IDLE, COMPLETED)` return unless eager; constants.py l.269 `EAGER_INBOX_DELIVERY = os.environ.get("CAO_EAGER_INBOX_DELIVERY", "false")` (needs provid [CONFIRMED] 6. Claude Code auth is the CLI's own ('Anthropic API Key or Claude Subscription'; 'agents remain full CLI processes with their native authen [CORRECTED] 7. There is no periodic supervisor loop or hang taxonomy beyond the five statuses: status_monitor.py and fifo_reader.py never send input to  → Core holds: neither status_monitor.py nor fifo_reader.py contains any send_input/send_keys path (status_monitor's stale-PROCESSING fallback `_fresh_capture_pane_status` only re-derives status); fifo_reader.py l.716-739 o [CORRECTED] Conclusion detail: issues filed Sep 4, 2026 (#735-#739). → #735, #736, #737, #739 (and #733) are issues opened Sep 4, 2026; #738 is a pull request ("test(examples): avoid duplicate test package names"), not an issue. [CORRECTED] Conclusion detail: Announced on the AWS Open Source Blog / @AWSOpen 2025-10-22; v2.0.0 2026-03-26, v2.3.0 2026-07-12, v2.4.1 2026-08-04. → Release dates confirmed from CHANGELOG.md: [2.0.0] 2026-03-26, [2.3.0] 2026-07-12, [2.4.1] 2026-08-04 (also [1.0.0] 2026-01-23, [2.2.0] 2026-06-02). The 2025-10-22 AWS blog announcement could NOT be verified: aws.amazon. [CONFIRMED] Conclusion detail: works_with_claude_code_cli = Yes — first-class claude_code provider builds `claude --dangerously-skip-permissions` (or `-

#### Paperclip (paperclipai/paperclip)

- **URL:** https://github.com/paperclipai/paperclip
- **Licence:** MIT (LICENSE file: "MIT License / Copyright (c) 2025 Paperclip AI"; README footer: "MIT © 2026 Paperclip Labs, Inc")
- **Status / last activity:** active — 2026-09-04 (commits page shows 30 commits under "Commits on Sep 4, 2026" / "Sep 3, 2026", top committer cryppadotta; latest release v2026.831.1 on 2026-09-02, v2026.831.0 on 2026-08-31; 4,172 commits 
- **Popularity:** n/a
- **Supervisor:** ai+rules
- **Drives Claude Code:** Yes, first-class: `claude_local` is the flagship adapter and the maintainers say "Paperclip runs 'claude' command locally to invoke CC like we users do instead of API integration" (Discussion #2698). It drives Claude Code ONLY headlessly — `claude --print --output-format stream-json --verbose [--resume]` with stdin prompt, or via `claude-agent-acp` (ACP engine, default on Node >= 24.11). It does n
- **BYO subscription:** Yes. docs/adapters/claude-local.md lists three auth modes: ANTHROPIC_API_KEY, CLAUDE_CODE_OAUTH_TOKEN, or a Claude Code subscription login (`claude login`, ~/.claude/.credentials.json); quota.ts reads https://api.anthropic.com/api/oauth/usage and parses CLI `/usage` for the 5-hour window, weekly (al
- **Mechanism:** Paperclip is a Node.js/TypeScript server + React UI ("control plane") that models a fleet as a company: org chart, goals, issues/tickets, budgets, approvals, board. Agents are NOT persistent processes; they run in "heartbeats" — short runs woken by a timer (intervalSec), an assignment/checkout, an on_demand button/API call, or an automation. A DB-backed wakeup queue coalesces wakeups ("if an agent is already running, new wakeups are merged"), runs a budget preflight, resolves the execution workspace (git worktree / managed checkout / SSH or sandbox target), injects secrets + skills, then invokes the agent's adapter. Run states: queued/running/succeeded/failed/timed_out/cancelled with timeoutSec + graceSec force-kill. The `claude_local` adapter spawns the local Claude Code CLI headless — execute.ts builds `["--print","--output-format","stream-json","--verbose"]` plus `--resume <sessionId>
- **Performance evidence:** None published on throughput, fleet sizes or benchmarks. Only adoption metrics: ~80.0k stars / 14.7k forks / 392 watchers / 4,172 commits / ~2.2k issues on 2026-09-04; launched early March 2026 and hit 30k stars in ~3 weeks (search-snippet sources). Anecdotal scale claims only: founder @dotta ran "20+ Claude Code windows" for an automated hedge fund; README pitches "If you have twenty [agents] — y
- **Maturity / risk:** Very active and fast-moving (30 commits in 2 days, releases roughly weekly, four release channels canary/nightly/beta/stable since v2026.817.0, managed self-updating install) but still churning: breaking changes in consecutive releases (Node >= 24.11 required, chat-style tasks made mandatory, experimental Cloud Sync removed), fresh open bugs on the run path (#12831 codex_local ACPX stalls with "request timed out", #12750 runs started without an issue can never write, #12727 queued-run staleness 
- **Gap to NOSTROMO:** D1: a pty broker that owns interactive Claude Code TUI sessions — full-byte capture, screen serialisation, keystroke/control-key injection, ready/paused/user-ac; D3: an autonomous act-don't-ask loop with a hang taxonomy (idle prompt, busy-stuck spinner, permission prompt, drifting, context-full /compact, rate-limit stall; D4: doctrine-driven adjudication (attack-large-work, no-shortcuts, two-strike reframe, pick-recommended) that answers request_confirmation/Decisions automatical; D5: file-level collision detection across clones sharing a git remote, git-push 'pull now' broadcast, and a queue/ack push bus between workers (Paperclip only h; D8: multi-account Claude credential hot-swap on quota exhaustion with per-account 5h/weekly reset countdowns (quota is read but only for retry backoff; issue #2; D7: hourly adversarial plan-fidelity audit fan-out writing bias hints back to the fast loop (watchdogs and the Learning agent are not this)
- **Effort to close gap (agent estimate):** Roughly 15–20 engineer-weeks for one senior engineer already fluent in the Paperclip monorepo, and that is optimistic because the biggest gap fights the architecture. Breakdown: (a) an interactive-session adapter kind + runner driver with pty ownership, screen serialiser and keystroke/control injection (D1) ~5–6 wk — every existing adapter, the ACP engine and the run state machine assume a one-sho
- **Unique advantages over NOSTROMO:** Adoption and ecosystem: ~80k stars, 14.7k forks, a plugin SDK with 15+ community plugins (bidirectional Slack/Discord/Telegram, Linear/GitHub sync, Obsidian), a; Multi-harness by design: 12 adapters (Claude Code, Codex, Gemini, Cursor local+cloud, Kimi, OpenCode, Pi, Grok, Hermes, OpenClaw) plus generic process/HTTP adap; Structured, durable state in Postgres (issues with atomic checkout, runs, cost events, approvals, decisions, activity log, import/export spec) instead of markdo; Hard dollar governance: per-agent and per-company monthly budgets with 80% warn / 100% auto-pause and per-wake preflight caps, cost attribution by provider/mode; Execution-workspace model: per-issue git worktrees or managed clones, supervised long-running runtime services and one-shot jobs, SSH and managed-sandbox (Dayto
- **Adversarial verification:** reliability=high. [CONFIRMED] Licence is MIT: LICENSE file reads "MIT License / Copyright (c) 2025 Paperclip AI" and the README footer reads "MIT © 2026 Paperclip Labs, I [CONFIRMED] Last activity is 2026-09-04: master commits page shows a "Commits on Sep 4, 2026" block (e.g. "fix(server): honor proxy trust for forwarded  [CORRECTED] Star count is ~80.0k on 2026-09-04 (repo header 80.0k; org page 79,996), with 14.7k forks, 392 watchers and 4,172 commits on master → Same-day re-read: repo header 80.0k stars, 14.7k forks, 392 watchers — match. Org page (github.com/paperclipai) now shows 80,001 stars (researcher saw 79,996 — a few hours' drift). Commit count on master is now 4,175, no [CORRECTED] Paperclip drives Claude Code only headlessly: claude-local execute.ts builds args ["--print","--output-format","stream-json","--verbose"] (+ → The TASK-EXECUTION half is confirmed verbatim from packages/adapters/claude-local/src/server/: execute.ts buildClaudeArgs starts `const args = ["--print", "--output-format", "stream-json", "--verbose"]; if (resumeSession [CORRECTED] Unattended stuck-worker recovery is human-terminated since v2026.831.0 (2026-08-31): "Silent-run detection no longer takes action on its own → Both quotes are verbatim in the v2026.831.0 release notes ("Silent-run detection no longer takes action on its own. Output silence still surfaces as a suspicious/critical level on active-run summaries in the UI, but it n [CONFIRMED] Quota handling is read-only + backoff, not failover: quota.ts fetches https://api.anthropic.com/api/oauth/usage (5-hour, weekly all/Sonnet/O [CORRECTED] works_with_claude_code_cli = "Yes, first-class: claude_local is the flagship adapter and the maintainers say 'Paperclip runs claude command  → The substantive point is true from code (execute.ts spawns the local `claude` binary; @paperclipai/adapter-claude-local is a first-class server dependency alongside 9 other adapters). But the attribution is wrong: the qu

#### Agent Orchestrator (AO) — Untrivial-ai/agent-orchestrator (formerly ComposioHQ/agent-orchestrator)

- **URL:** https://github.com/Untrivial-ai/agent-orchestrator
- **Licence:** Apache-2.0 (LICENSE file: "Apache License Version 2.0, January 2004 … Copyright 2026 Untrivial")
- **Status / last activity:** active — Commits on main dated "Sep 4, 2026" (4 merged PRs that day, #4865–#4874, ≥10 distinct authors across the last 10 commits); latest stable release v0.12.10 on Aug 31, 2026; automated nightlies v0.12.11-
- **Popularity:** 10.9k GitHub stars, 1.5k forks (repo page, Sep 4 2026); issue/PR numbering at #4902 with 409 open issues; ~4 PRs merged per day from ≥10 distinct committers in the most recent 10 commits; daily automa
- **Supervisor:** rules
- **Drives Claude Code:** Yes, first-class. adapters/agent/claudecode builds `claude [--session-id <uuid>] [--permission-mode acceptEdits|auto|bypassPermissions] [--append-system-prompt-file <path>] -- <prompt>` and runs it as an interactive TUI inside AO's bundled tmux (so it starts in interactive mode, not -p), or as a Chat session over Claude Code's native protocol; restore is `claude [--permission-mode] --resume <agent
- **BYO subscription:** Yes. AO is free Apache-2.0 software that execs the user's own installed CLIs; the daemon "is the parent of every agent session (it execs tmux, which runs claude/codex, etc.)" and passes through the login-shell environment (ANTHROPIC_API_KEY, OPENAI_API_KEY, GH_TOKEN) — so Claude Code runs on whateve
- **What it is:** An Apache-2.0 "Agent IDE" for running and supervising fleets of coding agents: a Go daemon plus Electron/React desktop app (and Expo mobile client) that gives each task its own git worktree, branch and agent session (26 harnesses, Claude Code first-class, run either as an interactive TUI inside bundled tmux/conpty or headlessly via a native Chat controller), derives a live Kanban (Working / Needs you / In review / Ready to merge) from hook-reported activity state plus GitHub PR/CI/review facts, and automatically routes CI-failure logs, review comments and merge conflicts back to the owning agent — with an optional "human-facing" orchestrator agent session that plans and spawns/redirects work
- **Mechanism:** A Go daemon (127.0.0.1:3001, loopback, deliberately unauthenticated) supervised by an Electron/React desktop app; `ao` is a thin Cobra HTTP client (every product command "resolves to a daemon HTTP route", handshake via ~/.ao/running.json). Every session = one git worktree + branch ("AO gives the worker its own branch and worktree"; scratch sessions get branchless dirs) and exactly one committed controller: TUI (agent runs inside a bundled tmux on macOS/Linux, conpty on Windows) or Chat (a "native protocol controller without an agent terminal runtime", persistent provider host per ADR 0003). 23+ agent adapters under backend/internal/adapters/agent build the launch argv and install hooks; for Claude Code the hooks (SessionStart, UserPromptSubmit, PreToolUse, PostToolUse, PostToolUseFailure, PermissionRequest, Stop, Notification, SubagentStop, SessionEnd) are merged into the worktree's .cla
- **Performance evidence:** Self-reported only, no independent benchmarks. The metrics-v1 release note (Feb 20, 2026, one week after inception) claims "30 concurrent agents running at peak", "84% of PRs created by AI agent sessions", "8 days from first commit to 43k lines of TypeScript", "3,288 test cases across 71 test files", "61 PRs merged, 27 in a single day". Discussion #526 (Mar 18, 2026) admits "polling-based detectio
- **Maturity / risk:** Pre-1.0 (v0.12.10 stable, daily nightlies) and mid-rewrite: the original TypeScript plugin system (Feb 2026, 8 slots, Slack notifier, YAML config) has been replaced by a Go daemon + Electron app since roughly mid-2026; the npm CLI is frozen at 0.10.0 and docs are partly marked "Historical". Ownership moved ComposioHQ → Untrivial-ai; a hosted cloud plane (WorkOS/NodeOps) is under construction, so the commercial direction may pull effort away from the local product. Reliability bugs filed Sep 1–4,
- **Gap to NOSTROMO:** An autonomous supervisor loop (a /tick equivalent) that acts on idle / waiting_input / blocked / no_signal / dead sessions — AO's lifecycle reactions fire only ; A raw control-key + digit/option injection API (C-c, esc, Enter, 1-9) into TUI sessions — `ao send` is text + implicit Enter and by design refuses decision dial; Time-based hang taxonomy: busy-stuck (same screen ≥N min), context-full → /compact, rate-limit stall, usage-cap park + re-kick after reset, drifting — AO's five; Doctrine-driven adjudication of worker pickers/questions/permission prompts (attack-large-work, no-shortcuts, two-strike, pick-recommended) — none exists; `bloc; Event relay from worker lifecycle (finished, needs_input, PR merged) into the orchestrator agent so the AI tier runs unattended — today the orchestrator is 'hum; Plan-file-as-definition-of-work, fleet-status memory file, per-tick JSONL decision log and stop-when-plan-complete
- **Effort to close gap (agent estimate):** Roughly 16–24 engineer-weeks for one senior Go engineer already fluent in AO's ports/adapters layout, i.e. 4–6 months, and realistically as a fork. Reasoning: the substrate is unusually good (tmux runtime with styled capture-pane, hook-derived activity states, sessionguard, a reactions engine with dedup, SCM observer, notify hub, SQLite/CDC), so the supervisor tick + timer-based taxonomy + control
- **Unique advantages over NOSTROMO:** Multi-harness by design: 26 agent adapters (Claude Code, Codex, Cursor, Aider, Copilot, Goose, Amp, Droid, Kimi, Qwen, …) behind one ports interface, per-projec; Hook-derived, structured activity state instead of screen inference: Claude Code hooks (PermissionRequest, Notification idle_prompt/agent_needs_input/permission; Durable, queryable fleet state: SQLite with trigger-fed change_log as the single event source (CDC), display status derived at read time and never stored, save-; A complete PR/CI/review loop the daemon runs without a human: GitHub polling with ETags and GraphQL batching, CI-failure log injection with unlimited retries, r; Chat mode: a headless native-protocol controller with persisted conversations, queued turns, steer, and proof-gated TUI↔Chat handoff — Nostromo drives only the 
- **Adversarial verification:** reliability=medium. [CONFIRMED] Licence is Apache-2.0 with 'Copyright 2026 Untrivial' in the LICENSE file [CORRECTED] 10.9k stars / 1.5k forks on Sep 4, 2026; latest commits on main under 'Commits on Sep 4, 2026'; latest stable v0.12.10 (Aug 31, 2026) with n → Stars 10.9k, forks 1.5k, watchers 37, 2,567 commits — confirmed from the repo page. Commit dates confirmed from the Atom feed's ISO timestamps (not the rendered header): newest 2026-09-04T16:22:57Z (#4903), 8 commits sta [CORRECTED] The daemon takes no automatic action on idle, waiting_input or blocked sessions: lifecycle/reactions.go only reacts to PR facts, the Claude  → Path is backend/internal/lifecycle/reactions.go (1092 lines). Largely right but over-broad in two ways. (1) The merge-conflict nudge is deliberately EXEMPTED from the needs-input gate: ApplyPRObservation queues it with u [CONFIRMED] The orchestrator is a human-driven agent session, not an unattended supervisor: system prompt begins 'You are the human-facing orchestrator  [CORRECTED] Claude Code is launched as an interactive TUI inside AO's bundled tmux via `claude [--session-id] [--permission-mode acceptEdits|auto|bypass → Core claim holds; the argv is incomplete. Interactive: claudecode.go:12 'Claude Code starts an interactive session by default (no -p/--print)'. tmux: backend/internal/tmuxbin/resolve.go resolves the packaged desktop's bu [CORRECTED] Claude Code multi-account management, hot switching and Anthropic OAuth usage-window tracking are NOT on main (they live in PR #4813, open s → PR #4813 'feat(claude): add account management and hot switching' (whoisasx, branch codex/claude-code-account-management) is Open, opened Sep 2, 2026 — confirmed. Grep of the shallow clone of main (feef57b) for claude-ac

#### Multica (multica-ai/multica)

- **URL:** https://github.com/multica-ai/multica
- **Licence:** "Multica License" = full Apache-2.0 text (Part II) plus Part I additional conditions: you may not use the source to provide a hosted service to third parties or embed Multica in a product/service that
- **Status / last activity:** active — 2026-09-04 — commits on main ("Commits on Sep 4, 2026", e.g. MUL-7053 fix(daemon), #8032) and release v0.4.40 the same day; releases ship most weekdays (v0.4.37 Aug 31, v0.4.38 Sep 2, v0.4.39 Sep 3). 
- **Popularity:** 48.9k GitHub stars (48,858), 6.3k forks, 175 watchers, 5,161 commits on main, 834 open issues, 645 open PRs as of Sep 4, 2026; third-party posts reported ~5.9k stars with 1,500+/day in April 2026, i.e
- **Supervisor:** rules
- **Drives Claude Code:** Yes, headless only. The daemon spawns the user's locally installed `claude` binary with `-p --output-format stream-json --input-format stream-json --verbose --permission-mode bypassPermissions --disallowedTools AskUserQuestion` (+ `--model`, `--effort`, `--max-turns`, `--resume`, `--strict-mcp-config` as configured); `-p` and the protocol flags are blocked from user override (`claudeBlockedArgs`);
- **BYO subscription:** Yes. The platform itself needs no Anthropic key (SELF_HOSTING.md requires only JWT_SECRET; Resend/Google OAuth optional); the machine running agents "needs at least one supported CLI installed and authenticated", so Claude Code runs on whatever login the user's `claude` has (Pro/Max or API key). Cav
- **What it is:** A "managed agents" platform: a Linear-style issue board where AI coding agents are first-class assignees. A Go server + PostgreSQL holds workspaces/issues/projects/runs/comments; a Go daemon on each developer machine (or a Multica-cloud runtime) auto-detects installed agent CLIs (26, incl. Claude Code, Codex, Cursor, Copilot, Gemini, OpenCode, Kimi), claims tasks over WebSocket, spawns the CLI headless inside a per-task git worktree, streams tool calls/tokens back, and lands the result in review. Adds Squads (an AI leader agent routes an issue to the best-suited member), Autopilots (cron/webhook-triggered tasks such as standups/audits), a Skills library, two-way Slack plus Telegram/Lark/Ding
- **Mechanism:** Board-driven dispatch, not pty supervision. (1) A human (UI, CLI, API, Slack /issue, @-mention, chat, or an Autopilot cron) assigns an issue to an agent or squad. (2) The server creates a run and pushes a wake over WebSocket to the daemon bound to that agent's runtime; the daemon claims via HTTP (`/api/daemon/tasks/claim`, batch with legacy per-runtime fallback; 30 s poll and ≤3 m WS claim-poll as catch-up). Heartbeat every 15 s. (3) The daemon creates a `git worktree` off a shared bare clone in `.repos/`, downloads the skill bundle, and spawns the provider CLI; for Claude: `claude -p --output-format stream-json --input-format stream-json --verbose --permission-mode bypassPermissions --disallowedTools AskUserQuestion` plus optional `--model/--effort/--max-turns/--resume <sessionID>/--strict-mcp-config`; `-p`, `--output-format`, `--input-format`, `--permission-mode`, `--mcp-config`, `--ef
- **Performance evidence:** None published by the vendor (no throughput, benchmarks or case studies in README/SELF_HOSTING/CLI_AND_DAEMON; docs site multica.ai was egress-blocked). Third-party/anecdotal only: a toolchew.com review titled "Running a 16-Agent Team on a €4.49/mo Server" (domain egress-blocked; title/snippet only, also cites a daemon port-19514 collision bug); issue #1326 reporter ran ~25 agents on one daemon (1
- **Maturity / risk:** Young but hyper-active: first release Jan 16, 2026 (a macOS ACP desktop client), pivoted to a server-based board platform, now v0.4.40 with releases most weekdays and 5,161 commits by Sep 4, 2026; many commits are co-authored by "multica-agent" (dogfooding). Risks: (1) a recurring bug class in the dispatch/claim/run state machine — #1911 runs stuck `running` after clean exit (false stuck-detection → duplicate dispatch → wasted tokens), #1326 agents bound to stale runtime UUIDs after daemon resta
- **Gap to NOSTROMO:** A pty broker that owns interactive `claude` TUI sessions: screen serializer, raw byte ring, keystroke and control-key injection, ready detector — Multica has no; A content-aware supervisor loop with a hang taxonomy (empty idle prompt, buffered text, busy-stuck, permission prompt, picker/option list, context-full → /compa; An LLM controller applying adjudication doctrine (attack-large-work, no-shortcuts, two-strike reframe, pick-recommended) to answer worker questions/pickers; Mul; Cross-clone coordination for clones sharing a git remote: file-level collision detection on uncommitted edits, push→'pull now' broadcast with one-shot dedup, a ; Hourly plan-fidelity deep audit: subagent fan-out with adversarial verify, bias hints consumed by the fast loop, operator digest, bus-health assertions; Multica; Quota governance: per-account Claude Max 5h/weekly utilization and reset countdowns, multi-account credential hot-swap under Claude's own lock, wait-for-reset t
- **Effort to close gap (agent estimate):** Roughly 14–18 engineer-weeks to reach Nostromo's unattended-fleet behaviour on top of Multica, and it fights the product's architecture: pty broker + screen serializer + injection guards ≈ 3–4 wk (a new subsystem in the Go daemon; upstream blocks `-p` override on purpose, so this is a fork-level change); LLM controller loop with hang taxonomy, same-tick recovery, doctrine adjudication, fixtures/te
- **Unique advantages over NOSTROMO:** Multi-harness by design: 26 agent CLIs (Claude Code, Codex, Cursor, Copilot, Gemini, OpenCode, Kimi, Hermes, Qwen, Grok, …) behind one adapter interface with pe; Structured, queryable state: PostgreSQL-backed issues/projects/runs/comments with a timestamped tool-call execution log, per-agent and per-issue token/cost acco; A real multi-user team product: workspaces, owner/admin/member roles, per-member agent permissions, task-scoped `mat_` tokens, humans and agents on the same boa; Adoption and velocity: 48.9k stars, 6.3k forks, 5,161 commits, 834 open issues with detailed community bug reports, releases most weekdays, a Helm chart and ins; Broader remote surfaces: native iOS/iPad app, Electron desktop on macOS/Windows/Linux, two-way Slack (slash commands, in-thread replies) plus Telegram, Lark, Di
- **Adversarial verification:** reliability=high. [CONFIRMED] The canonical repo is https://github.com/multica-ai/multica with 48.9k stars (48,858 on the org page), 6.3k forks, 5,161 commits and 834 ope [CORRECTED] The licence is the 'Multica License': Apache-2.0 text plus additional conditions forbidding use of the source to provide a hosted service to → Licence text, structure and copyright CONFIRMED from raw LICENSE + NOTICE: 'Multica License', '© 2025-2026 Multica, Inc.', Part I additional conditions (hosting for third parties needs a commercial licence — 'A publicly  [CONFIRMED] Last activity is Sep 4, 2026 (commits on main and release v0.4.40); the first release v0.1.0 was Jan 16, 2026, so the project is under nine  [CONFIRMED] Claude Code is driven headless only: server/pkg/agent/claude.go hardcodes `-p --output-format stream-json --input-format stream-json --verbo [CORRECTED] Supervision is rules-only, not AI: idle and tool watchdogs default 2h, `MULTICA_AGENT_TIMEOUT` defaults to 0, prepare and dispatch timeouts  → CONFIRMED: rules-based (no LLM supervisor anywhere in daemon/service/taskfailure code seen); daemon/config.go DefaultAgentIdleWatchdog = 2 * time.Hour (MULTICA_AGENT_IDLE_WATCHDOG; history 5m→30m→2h), MULTICA_AGENT_TOOL_ [CONFIRMED] Slack is two-way in the current tree (server/internal/integrations/slack has inbound.go, slash_command.go, replier.go) and a native iOS/iPad

#### repomon + repomind (AliHamzaAzam/repomon)

- **URL:** https://github.com/AliHamzaAzam/repomon
- **Licence:** Apache-2.0 (LICENSE = Apache License 2.0 text; NOTICE: "Copyright 2026 Ali Hamza Azam")
- **Status / last activity:** active — 2026-08-29 (latest commit c30a61c "chore: bump version to 0.8.1" and tags v0.8.1 / desktop-v0.8.1, ground-truthed from git log of a clone; GitHub /commits/main shows "Commits on Aug 29, 2026"). First 
- **Popularity:** 17 stars, 0 forks, 0 issues (open or closed), 0 external contributors (all 846 commits by the author), ~3 PRs visible on GitHub (106 self-merged branches in git). Listed in andyrewlee/awesome-agent-or
- **Supervisor:** ai+rules
- **Drives Claude Code:** Yes — Claude Code is the primary and best-supported backend: workers are spawned as `claude` (optionally `--permission-mode acceptEdits|plan`, `--model`, `--effort`, with `/effort ultracode` injected as first input), status is read from Claude's transcript JSONL + pane text, and repomind itself is a Claude Code session launched with `--mcp-config/--append-system-prompt/--allowedTools/--session-id`
- **BYO subscription:** Yes — it drives whatever CLIs are installed under the user's own logins; no API key is required by repomon itself. The usage probe enumerates Claude accounts by `CLAUDE_CONFIG_DIR` variants and reads each one's `/usage` (5h + weekly % + reset time) via a hidden throwaway session. Only the optional A
- **What it is:** "Mission control for a fleet of AI coding agents across all your repos" — a Rust workspace (repomon-core, repomon-daemon = `repomond`, repomon-tui = `repomon`, repomon-mcp, repomon-host for Windows ConPTY) plus a Tauri desktop app ("Mission Control", ~30k lines TS) that runs Claude Code / Codex / OpenCode / Antigravity / Hermes / Cursor / Aider workers in durable tmux windows, one per git-worktree "lane", across many repos. "repomind" is the optional fleet orchestrator: an ordinary Claude Code (or Codex/Antigravity/OpenCode) session the daemon launches in its own tmux window, wired over stdio MCP to a policy-enforcing tool surface (spawn/steer/approve/merge lanes). Aimed at a developer with 
- **Mechanism:** Daemon-centric: `repomond` owns SQLite (lanes, sessions, mail, supervision_log, journal, notes, playbooks, schedules), file watchers, a gix git layer, and the agent runtime behind a `SessionBackend` trait — on Unix every trait method "renders to tmux subcommands (new-window, capture-pane, send-keys, resize-window, pipe-pane, attach, kill-window)". Clients (TUI, Tauri desktop, remote WebSocket bridge, MCP server) speak the same JSON-RPC over a Unix socket / named pipe. Worker status is derived by per-kind `AgentMonitor`s — for Claude, parsing `~/.claude/projects/<cwd>/<session>.jsonl` (running/waiting/tool counts) plus fixture-tested pane-text detectors for permission/plan/trust dialogs, usage-limit pauses, and an optional dxkit stop-gate ledger — no Claude hooks are used. repomind = `orchestrator.start` spawns `claude --mcp-config <file> --append-system-prompt <9 KB persona> --allowedToo
- **Performance evidence:** None published. No benchmarks, throughput numbers, fleet-size case studies or user counts. The only sizing statements are design targets: "5-15 active projects", default cap of 4 concurrent agents per repomind session, 100 actions/session, 50,000-line scrollback on the Windows host. STATUS.md (2026-08-13) describes only internal isolated exercises ("Mission Control was exercised against an isolate
- **Maturity / risk:** Very young and very fast-moving: first commit 2026-05-29, v0.1.0 tagged 2026-06-18, v0.8.1 on 2026-08-29 — 55 tags and 846 commits in 13 weeks, with 106 self-merged feature branches. Bus factor is 1: every commit is by Ali Hamza Azam (two emails, same person); 17 stars, 0 forks, 0 issues open or closed, no external PRs, no HN/Reddit/blog coverage found — i.e. no evidence of anyone but the author running it, so bugs surface only as the author hits them. Engineering hygiene is unusually good for a
- **Gap to NOSTROMO:** A periodic autonomous controller loop (Nostromo /tick) that re-tasks end_of_turn/idle workers from a plan — repomind only acts on a human's chat goal and return; Reverse the locked design that DECISION-class questions are never answered (approve_agent refuses them; persona forbids it) and add adjudication doctrine: pick-; Hang taxonomy beyond permission/decision/end_of_turn/rate-limited/stall: busy-stuck (spinner + unchanged screen), context-full → /compact, drifting, buffered-bu; Plan-driven operation: a single MASTER_PLAN file as the definition of work, ORCHESTRATOR_STATUS fleet memory, per-tick categorized decision JSONL, and stop-when; Deep periodic audit: plan-fidelity subagent fan-out with adversarial verification writing coordination hints consumed by the fast loop (standing runs are one bo; Multi-account Claude Max credential failover (usage probe exists per config dir; no hot-swap of the active login)
- **Effort to close gap (agent estimate):** Roughly 12–18 engineer-weeks for one strong Rust+Claude-Code engineer to reach Nostromo's unattended-fleet behaviour on top of repomon, because the substrate Nostromo spends most of its code on (pty/tmux capture+inject, dialog parsing, per-pane state, audit log, MCP tool server, mail bus, remote bridge, desktop UI) already exists and is tested. Breakdown: never-idle /tick controller loop + hang ta
- **Unique advantages over NOSTROMO:** Multi-harness by design: a SessionBackend + per-kind AgentMonitor abstraction runs Claude Code, Codex, OpenCode, Antigravity, Hermes, Cursor and Aider workers, ; Cross-platform including native Windows (ConPTY host process with named-pipe control protocol and 50k-line server-side scrollback), plus a zero-setup Tauri desk; Public Apache-2.0 code with versioned releases (v0.8.1), NOTICE file, 8 docs pages and a JSON-RPC protocol reference — Nostromo is private; Guardrails are server-enforced in the MCP layer rather than prompt doctrine: autonomy levels, per-session action cap (env-tunable), 15 s send-dedupe, single-use; A fixture-tested rules engine for permission dialogs: 9 semantic classes, provable repo-scoping (no `..` traversal), hardcoded always-escalate sniffer (force pu
- **Adversarial verification:** reliability=high. [CONFIRMED] 1. Repository is licensed Apache-2.0 (LICENSE = Apache 2.0 text; NOTICE reads 'Copyright 2026 Ali Hamza Azam'). [CONFIRMED] 2. Last activity 2026-08-29: latest commit c30a61ca 'chore: bump version to 0.8.1', tags v0.8.1/desktop-v0.8.1 on that date; first commit 20 [CONFIRMED] 3a. As of 2026-09-04 the repo shows 17 stars, 0 forks, 0 issues (open or closed), and is listed in andyrewlee/awesome-agent-orchestrators un [UNVERIFIABLE] 3b. No HN/Reddit/blog coverage was found in five web searches. [CONFIRMED] 4. repomind is an ordinary Claude Code session launched by the daemon in a tmux window as `claude --mcp-config <file> --append-system-prompt [CONFIRMED] 5. repomon does not autonomously adjudicate worker questions: `approve_agent` returns an error for DECISION-class dialogs ('Refusing to auto [CONFIRMED] 6. Agent Supervision (shipped v0.7.3, 2026-08-19) is disabled by default (global switch + per-lane opt-in), classifies dialogs into 9 classe [CONFIRMED] 7. The source tree contains no Slack/Telegram/Discord integration, no Claude hook ingest, no cross-clone collision or git-pull broadcast log [CONFIRMED] Conclusion: works_with_claude_code_cli = Yes — workers spawned as `claude` with optional `--permission-mode acceptEdits|plan`, `--model`, `-

#### OpenAI Symphony (spec + Elixir reference implementation)

- **URL:** https://github.com/openai/symphony
- **Licence:** Apache-2.0 (LICENSE file is the verbatim Apache License 2.0 text; README badge 'Apache License 2.0'; NOTICE file present)
- **Status / last activity:** preview — 2026-08-12 — commit 'Scrub GitHub and GitLab authentication token aliases (#119)' on main (github.com/openai/symphony/commits/main, header 'Commits on Aug 12, 2026'). Prior burst Jul 18–24, 2026 (five
- **Popularity:** 27.0k GitHub stars, 2.8k forks, 177 watchers (repo page, 2026-09-04); secondary sources report ~13k stars in the first three weeks after the 2026-04-27/28 launch and 25k+ by June 2026; Hacker News fro
- **Supervisor:** rules
- **Drives Claude Code:** Not natively. SPEC.md: 'The launched process MUST speak a compatible app-server protocol over stdio' — i.e. the Codex app-server JSON-RPC protocol; `codex.command` is a shell string but only Codex-protocol-compatible binaries qualify, and the Elixir client (`lib/symphony_elixir/codex/app_server.ex`) is Codex-specific. Claude Code works only via community glue, all of it HEADLESS (`claude -p` / `--
- **BYO subscription:** Yes for Codex: Symphony holds no LLM credentials — it only needs tracker credentials (Linear API key / GitHub token / Jira etc.); the agent authenticates via the Codex CLI's own login (`~/.codex/auth.json`, which the SSH e2e mounts into workers), i.e. a ChatGPT/Codex plan or OpenAI API key. For Clau
- **What it is:** OpenAI's open-source (Apache-2.0) specification plus 'experimental' Elixir reference implementation for turning an issue tracker into a control plane for coding agents: a daemon polls Linear/GitHub/Jira/Asana/GitLab for tickets in configured active states, gives each ticket an isolated per-issue workspace, launches a Codex app-server session with a WORKFLOW.md-defined prompt, keeps it turning (up to 20 turns) until the ticket leaves an active state, and restarts stalled/crashed sessions with backoff. The agent is prompted to produce 'proof of work' (validated tests, green CI, PR labelled and review comments addressed, a workpad comment) before moving the ticket to Human Review; a human moves
- **Mechanism:** A long-running Elixir/OTP daemon polls an issue tracker (Linear, GitHub Issues, Jira Cloud, Asana, GitLab adapters; `tracker.kind`) every `polling.interval_ms` (spec default 30 s; shipped WORKFLOW.md 5 s). Each poll cycle: reconcile running issues (stall/turn-timeout detection, terminal-state cleanup), fetch issues in `active_states`, sort by priority/created/identifier, dispatch while `agent.max_concurrent_agents` (default 10, optional `max_concurrent_agents_by_state`) slots remain. Per issue it creates a deterministic, sanitised workspace under `workspace.root` (hooks `after_create`/`before_run`/`after_run`/`before_remove`, typically `git clone`), renders the WORKFLOW.md Markdown body as the prompt (`{{ issue.identifier }}`, `{{ issue.title }}`, `{{ issue.description }}`, `attempt`), and launches `codex.command` (default `codex app-server`) via `bash -lc` in the workspace. The child MU
- **Performance evidence:** Only OpenAI's own launch claim: 'some internal teams saw landed pull requests rising 500% in the first three weeks' (openai.com/index/open-source-codex-orchestration-symphony/ — egress-blocked here; relayed by InfoWorld, Help Net Security, tessl.io and MindStudio search snippets, which also caveat it applies to 'some teams' that already had harness engineering + well-structured Linear boards). No 
- **Maturity / risk:** Self-described 'low-key engineering preview for testing in trusted environments' (README) and 'prototype software intended for evaluation only and is presented as-is' (elixir/README.md); v0.0.2 (2026-07-24). OpenAI has said it does not plan to maintain Symphony as a product — the intended path is fork/reimplement from SPEC.md (OpenAI stress-tested TS/Go/Rust/Java/Python ports). Repo has issue creation restricted (0 issues — no public bug tracker), 8 open PRs from Apr–May 2026 unreviewed (incl. #
- **Gap to NOSTROMO:** A Claude Code backend: an app-server-protocol shim over `claude -p --output-format stream-json` (borrowing clode-app-server) or an AgentBackend abstraction (oh-; The entire pty layer (D1): pty broker owning interactive `claude` TUIs, screen/scrollback reading, keystroke + control-key injection, ready detection, server-si; An acting supervisor with a hang taxonomy (D3): distinguish idle-prompt / busy-stuck / permission prompt / picker / context-full / rate-limit stall / usage cap ; An answer path for agent questions: today input-required/approval/MCP elicitation parks the issue in an in-memory blocked map with no reply until restart; Nostr; Cross-worker coordination (D5): file-level collision detection across workspaces sharing a git remote, git-push 'pull now' broadcast, push bus with queue/ack — ; Plan-file mode + durable fleet memory + per-tick decision log (D6) and the hourly plan-fidelity/adversarial audit fan-out with hint feedback (D7) — absent; even
- **Effort to close gap (agent estimate):** Roughly 25–35 engineer-weeks to reach Nostromo's unattended-fleet behaviour starting from Symphony, and most of it is net-new rather than extension: Claude Code app-server shim/backend 2–3 wk (community shims to borrow); blocked-issue answer path + LLM doctrine adjudicator inside the Elixir loop 4–6 wk; pty broker + screen/keystroke layer + guards + human hand-off 6–10 wk (this is essentially rebu
- **Unique advantages over NOSTROMO:** Work-board as control plane: five maintained tracker adapters (Linear, GitHub Issues, Jira Cloud, Asana, GitLab) with provider-native agent tools (`linear_graph; Collision-free by construction: deterministic, sanitised per-issue workspaces (reused across retries, hooks for setup/teardown, cleanup on terminal state) inste; Typed worker protocol instead of screen scraping: Codex app-server JSON-RPC exposes turn completion, input-required, approval-required, rate-limit payloads and ; Erlang/OTP supervision trees and an explicit, documented run state machine with per-state concurrency caps, exponential backoff, hot-reloaded WORKFLOW.md, and t; A published, implementation-agnostic SPEC.md designed to be regenerated by an agent in any language (OpenAI stress-tested TS/Go/Rust/Java/Python ports); Apache-
- **Adversarial verification:** reliability=high. [CORRECTED] Licence is Apache-2.0 (LICENSE is verbatim Apache License 2.0 text; README badge). → Licence confirmed Apache-2.0: LICENSE opens 'Apache License / Version 2.0, January 2004' with the unmodified standard text (copyright line left as the '[yyyy] [name of copyright owner]' template); NOTICE reads 'Copyright [CONFIRMED] Last commit on main is 2026-08-12 ('Scrub GitHub and GitLab authentication token aliases (#119)'); 44 commits; two releases (v0.0.1 2026-07- [CONFIRMED] Repo shows 27.0k stars, 2.8k forks, 177 watchers, 0 open issues (issue creation restricted) and 8 open / 70 closed PRs as of 2026-09-04. [CORRECTED] Codex-only by specification (SPEC.md: launched codex.command process 'MUST speak a compatible app-server protocol over stdio'); Claude Code  → Spec part confirmed verbatim: SPEC.md line 478 'The launched process MUST speak a compatible app-server protocol over stdio', default command 'codex app-server', §10 'Implementations MUST send messages that are valid for [CORRECTED] When the agent requests operator input, approval or MCP elicitation, Symphony parks the issue as 'blocked' in an in-memory map with no autom → Mostly right, two corrections. Confirmed: elixir/README 'If Codex reports that operator input, approval, or MCP elicitation is required, Symphony keeps the issue claimed and exposes it as blocked ... Blocked entries are  [CONFIRMED] The proof-of-work/CI/PR gate is prompt- and skill-driven, not orchestrator-enforced: SPEC.md says ticket/PR/comment business logic 'lives in [CONFIRMED] All orchestrator runtime state is in memory ('Restart recovery is tracker-driven and filesystem-driven (without a durable orchestrator DB)') [UNVERIFIABLE] Only published performance figure is OpenAI's own 'some teams saw landed PRs rise 500% in the first three weeks' (openai.com launch post, re

#### Claude Code Agent Farm (claude_code_agent_farm) — with a note on the same author's ntm (Named Tmux Manager)

- **URL:** https://github.com/Dicklesworthstone/claude_code_agent_farm
- **Licence:** "MIT License (with OpenAI/Anthropic Rider)", Copyright (c) 2026 Jeffrey Emanuel. Standard MIT text plus a rider that forbids OpenAI, Anthropic, their affiliates and anyone acting on their behalf from 
- **Status / last activity:** dormant — Most recent commit on main: 2026-09-01 ("docs: explain how to point the cc alias at OpenCode/Codex (incl. npx), with caveats" — a README-only change answering issue #5 opened 2026-08-31). Last change 
- **Popularity:** 916 stars, 107 forks, 17 watchers, 49 commits, 0 open / 4 closed issues, no releases (GitHub, 2026-09-04). Listed on a few aggregator/skills sites (cultofclaude.com, awesome-claude-agents) but absent 
- **Supervisor:** rules
- **Drives Claude Code:** Yes — it is built around the INTERACTIVE `claude` TUI launched in tmux via the `cc` alias with `--dangerously-skip-permissions`; readiness/working/context/error detection is hard-coded Claude Code TUI string matching (mid-2025 prompt-box glyphs plus a 2026-03 patch for the "❯ Try" prompt), so it is sensitive to TUI redesigns. It does not use headless `-p`/stream-json or hooks. Since 2026-09-01 the
- **BYO subscription:** Yes — it drives whatever the local `claude` binary is logged into (Claude Max/Pro OAuth or API key); it backs up and, on corruption, restores ~/.claude/settings.json and serialises launches with a file lock because 20+ simultaneous `claude` starts were clobbering the settings file. Single account on
- **What it is:** A mid-2025 Python/tmux "farm" that launches 20–50 interactive Claude Code sessions (all in one project directory, all with --dangerously-skip-permissions), feeds each a workflow prompt (bug-fixing chunks from a lint/type-check problems file, best-practices sweeps, or a prompt-only lock-based "cooperating agents" protocol), and keeps them running with a rules-only monitor: poll each pane's visible text, classify ready/working/error/unknown by substring, track context %, and /clear-or-relaunch on low context, stale heartbeat, repeated errors or prolonged idleness. It is a fleet keep-alive and dashboard, not a supervisor that understands or answers what the agents are doing. The same author's n
- **Mechanism:** Single 2,991-line Python 3.13 script (typer + rich + subprocess; imports no LLM SDK). It creates one tmux session, one pane per agent (default 20, max_agents default 50), `cd`s every pane into the SAME project_path, takes an fcntl file lock and types the shell alias `cc` (= `ENABLE_BACKGROUND_TASKS=1 claude --dangerously-skip-permissions`) with an adaptive launch stagger (base 10 s, doubles to 60 s on a failed launch, halves on success), then pastes the workflow prompt. A monitor loop polls every check_interval seconds: `tmux capture-pane -p` (visible viewport only) is substring-matched — READY if any of "│ >", "? for shortcuts", "❯ Try ", "Welcome to Claude Code!" etc.; WORKING if any of "✻ Pontificating", "● Bash(", "✻ Running", "✻ Thinking", "esc to interrupt"; ERROR if any of ~40 strings ("Select login method:", "API key", "Rate limit exceeded", "Permission denied", "TypeError"...); 
- **Performance evidence:** None published. The README asserts "20+ Claude Code agents simultaneously (up to 50 with max_agents)" and budgets ~500 MB RAM per agent, and one commit message says the cooperating-agents prompt "Works amazingly well!", but there are no throughput numbers, benchmarks, run reports, or case studies in the repo, CHANGELOG or issues. Adoption signal: 916 stars / 107 forks / 17 watchers (GitHub page, 2
- **Maturity / risk:** Mid-2025 proof-of-concept that has settled into maintenance-only mode: one 2,991-line file, no tests directory in the tree, no releases, core logic unchanged since 2025-07-06 apart from a 2026-03-26 detection fix; still public and the maintainer reacts to issues (docs commit within a day of issue #5), but his active project is ntm. Technical risks: (1) status detection is brittle substring matching on the Claude Code TUI, which changes monthly — the ready indicators are mid-2025 box glyphs plus 
- **Gap to NOSTROMO:** A pty broker: own each session's pty (not tmux viewport polling), byte + text rings, scrollback, control-key API, cols/rows/ready state, bearer-auth HTTP+MCP su; Server-side injection guards: controller-role refusal, pause, user-active window after a human keystroke, ready gate — CCAF has none and will relaunch a pane a ; A supervising LLM controller session with a tick loop and a real hang taxonomy: distinguish idle prompt / buffered text / busy-stuck / permission prompt / picke; Doctrine-driven adjudication of worker questions and pickers (attack-large-work, no-shortcuts, two-strike reframe, pick-recommended) — CCAF never reads or answe; Headless worker driving via `claude -p --input-format stream-json --output-format stream-json` with a turn-state machine (D2); Orchestrator-enforced cross-worker coordination across separate clones: file-level collision detection keyed on shared git remote, git-push 'pull now' broadcast
- **Effort to close gap (agent estimate):** Roughly 20–30 engineer-weeks, i.e. effectively a rewrite in which CCAF contributes perhaps 1–2 weeks of reusable value (the fcntl launch lock + settings.json backup/restore, adaptive launch stagger, adaptive idle-timeout idea, and the portable cooperating-agents lock-protocol prompt). Breakdown: pty broker with rings, guards, auth, audit, MCP surface ≈ 4–5 wk; LLM controller tick loop with the ful
- **Unique advantages over NOSTROMO:** Radical simplicity: one Python file + tmux, no Rust daemon, Flutter GUI or MCP wiring — installable and auditable in an hour; runs anywhere tmux runs; Designed and tested for fleet sizes of 20–50 agents per box (Nostromo targets ~4–5), with concrete mitigations for that scale: fcntl-serialised launches to stop; Adaptive, data-driven idle timeout (3× median of the last 20 work→ready cycles, clamped 30–600 s) rather than fixed thresholds; Public and forkable (916 stars, 107 forks) under a permissive MIT-based licence; Nostromo is private; Harness-agnostic launch: `cc` is just an alias, so OpenCode/Codex/any interactive CLI can be farmed (monitoring degrades), whereas Nostromo is Claude-Code-speci

#### claude-swap (cswap) — with teamclaude and Claudexor as the adjacent multi-account quota-failover cluster

- **URL:** https://github.com/realiti4/claude-swap
- **Licence:** MIT ("Copyright (c) 2026 Onur Cetinkol"). teamclaude: MIT (KarpelesLab 2026). Claudexor: MIT (Anton Razzhigaev 2026).
- **Status / last activity:** active — 2026-09-02 — commits page header 'Commits on Sep 2, 2026' (merges of PR #298 adopt-session-credential and #258 menubar launchd service, version bump); release v0.26.0 tagged 2026-09-02 18:29 and PyPI 
- **Popularity:** ~2.3k GitHub stars, 245 forks, 524 commits, 42 open issues, 64 open PRs (repo page, 2026-09-04); PyPI package 'claude-swap' at 0.26.0; at least one maintained hardening fork (haotool/claude-swap, 1 st
- **Supervisor:** rules
- **Drives Claude Code:** Yes — purpose-built for the Claude Code CLI and VS Code extension. It manipulates Claude Code's own credential store under Claude Code's own lock protocol; a running interactive CLI session picks up the new account on its next message (Linux/Windows file store) or within the ~30 s Keychain cache (macOS) with no relaunch, and 'cswap run N' spawns a CLI session pinned to one account via a per-accoun
- **BYO subscription:** Yes, strictly BYO: each account is added by completing Claude Code's own OAuth login, then 'cswap add' backs up that credential; no API keys required (include_api_key_accounts defaults False, API-key accounts optional). Every account keeps its own limits and billing — the tool creates no capacity, i
- **What it is:** A Python multi-account switcher for Claude Code (CLI + VS Code extension) that backs up each account's OAuth credential and identity, hot-swaps the active account into Claude Code's own credential store without logout, polls Anthropic's OAuth usage endpoint for every account's 5-hour / 7-day utilization and reset times, and can rotate automatically before a limit is hit (threshold + cooldown + hysteresis, under Claude Code's own credential locks). It also runs parallel per-terminal sessions pinned to different accounts, maps directories to accounts, and shows a TUI/menubar usage dashboard. It is a quota-failover layer only — it has no view of or control over what a session is doing. teamclau
- **Mechanism:** Python 3.12+ CLI/TUI (uv/pipx install; optional macOS menubar via rumps, installable as a launchd LaunchAgent since v0.26.0). USAGE READING: not statusline JSON — it polls Anthropic's OAuth usage endpoint directly: GET https://api.anthropic.com/api/oauth/usage with 'Authorization: Bearer <accessToken>', 'anthropic-beta: oauth-2025-04-20', 'User-Agent: claude-swap/1.0' (src/claude_swap/oauth.py), parsing five_hour.{utilization,resets_at}, seven_day.{utilization,resets_at}, extra_usage.{is_enabled,used_credits,monthly_limit,utilization}, and a 'limits' array of per-model scoped windows (scope.model.display_name, percent, resets_at). Identity via https://api.anthropic.com/api/oauth/profile; token refresh via POST https://platform.claude.com/v1/oauth/token with client_id 00000000-0000-4000-8000-000000000001; refresh errors classified invalid_grant (permanent -> account quarantined), no_refre
- **Performance evidence:** None published for throughput, fleet sizes, user counts or case studies. The only quantitative material is engineering calibration inside poll_policy.py: an empirically observed cap of ~28-30 usage-endpoint requests per rolling ~60 min per account/token (a burst locks the account out for up to an hour; re-auth does not clear it), against which it targets <=~20 req/h; corroborated externally by ant
- **Maturity / risk:** Maturity: young but fast-moving and multi-contributor — 0.20.0 (Jul 11) to 0.26.0 (Sep 2, 2026) in eight weeks, 524 commits, 64 open PRs, a growing test suite with 3-OS coverage, plus a maintained fork (haotool/claude-swap) adding service install. The credential-swap core is unusually careful: mirrors Claude Code's lock pair and order, captures rotated refresh tokens back before switching, quarantines dead lineages, refuses foreign credentials, skips live session-owned accounts. Risks: (1) it de
- **Gap to NOSTROMO:** A pty broker that owns each Claude Code session (read every byte/screen snapshot, inject text + C-c/esc/enter) with WebSocket + HTTP + MCP surfaces and bearer a; A headless stream-json worker driver with a turn-state machine (D2); The autonomous /tick supervisor: hang taxonomy (idle, busy-stuck, permission prompt, drifting, context-full, rate-limit stall) with same-tick recovery actions a; Doctrine encoding for adjudicating pickers/questions (attack-large-work, no-shortcuts, two-strike reframe, pick-recommended) plus categorization fixtures (D4); Cross-worker coordination: git-remote-aware file-collision detection, push->'pull now' broadcast, a queued/acked push bus (D5); Plan-driven operation: MASTER_PLAN as definition of work, ORCHESTRATOR_STATUS fleet memory, per-tick JSONL decision log, stop-when-complete (D6)
- **Effort to close gap (agent estimate):** Roughly 22-30 engineer-weeks for one strong Rust/Flutter/agent-prompting engineer to take claude-swap to Nostromo's unattended-fleet behaviour. Reasoning: pty broker with WS/HTTP/MCP, guards and audit log ~3-4 wks; desktop term GUI with sidebar/bus/hand-off ~4-6 wks; the /tick + /super-tick supervisor (hang taxonomy, doctrine, categorization fixtures, plan/status memory, decision log, subagent aud
- **Unique advantages over NOSTROMO:** Autonomous quota failover is actually live and battle-tested in the field (cswap auto, 90%/300 s/10-pt defaults, dry-run, --once for cron), whereas Nostromo's a; Mirrors Claude Code's exact credential-lock pair and order (<config>/.oauth_refresh.lock for CC>=2.1.218 + legacy ~/.claude.lock, mkdir atomicity, 60 s stalenes; Captures the live credential back into its slot before every switch so rotated refresh tokens are never lost; dead-token quarantine (invalid_grant), credential ; Endpoint-budget engineering: measured ~28-30 req/h usage-endpoint cap, adaptive 60-1800 s cadence with TCP-style post-429 backoff and a 180 s shared serve TTL a; Richer usage parsing: extra_usage (paid overage) and per-model scoped limits (--model), plus a 'consume-first' strategy that burns the soonest-resetting weekly 
- **Adversarial verification:** reliability=high. [CONFIRMED] claude-swap is MIT-licensed: LICENSE reads 'MIT License / Copyright (c) 2026 Onur Cetinkol' [CONFIRMED] Last activity 2026-09-02: commits page header 'Commits on Sep 2, 2026' (merge of PR #298, #258, version bump), release v0.26.0 tagged 2026-0 [CORRECTED] Popularity as of 2026-09-04: ~2.3k stars, 245 forks, 524 commits, 42 open issues, 64 open PRs on the GitHub repo page → Repo page fetched 2026-09-04 shows 2.3k stars, 244 forks (not 245), 524 commits, 42 open issues, 64 open PRs, Python, MIT, not archived. The one-fork difference is a live-count fluctuation, not a substantive error. Could [CONFIRMED] Usage is read by polling GET https://api.anthropic.com/api/oauth/usage with a Bearer OAuth token and 'anthropic-beta: oauth-2025-04-20', par [CONFIRMED] A swap rewrites Claude Code's own credential store (~/.claude/.credentials.json or the macOS Keychain item) plus ~/.claude.json identity fie [CONFIRMED] Autoswitch defaults in settings.py: threshold 90.0, interval_seconds 60.0, cooldown_seconds 300.0, hysteresis_pct 10.0, strategy 'best', unh [CONFIRMED] The claude-swap README contains no Anthropic ToS disclaimer; teamclaude ships docs/compliance.md ('not legal advice'); Anthropic's legal pag

#### oh-my-claudecode (OMC; npm package oh-my-claude-sisyphus; formerly oh-my-claude-sisyphus, rebranded at v3.0.0)

- **URL:** https://github.com/Yeachan-Heo/oh-my-claudecode
- **Licence:** MIT (LICENSE: "Copyright (c) 2025 Yeachan Heo")
- **Status / last activity:** active — 2026-09-03 — commits page header "Commits on Sep 3, 2026" (~16 commits incl. "Merge pull request #3954 from Yeachan-Heo/release/v5.2.0"); release v5.2.0 dated "03 Sep 22:30"; SourceForge mirror shows 
- **Popularity:** ~39k GitHub stars and ~3.5k forks on 2026-09-04 (README '39k+'; third-party trackers 36.7k-38.8k earlier in 2026); repo created 2026-01-09; 232 releases by v4.14.6 (2026-06-09), 250+ releases by v5.2.
- **Supervisor:** ai+rules
- **Drives Claude Code:** Yes — it is a Claude Code plugin and `omc team` launches genuine `claude --dangerously-skip-permissions --model <m>` interactive TUI processes in tmux panes (model-contract.ts). In-session teams need CLAUDE_CODE_EXPERIMENTAL_AGENT_TEAMS=1 and track Claude Code 2.1.178+ semantics; tmux is required for `omc team` and rate-limit detection; also drives codex/gemini/grok/cursor-agent/agy CLIs. Windows 
- **BYO subscription:** Yes — README requirements: Claude Code CLI plus a Claude Pro/Max subscription or Anthropic API key; usage/rate-limit features read the user's own OAuth credentials (Keychain 'Claude Code-credentials' or ~/.claude/.credentials.json). Single account only — usage-api.ts and rate-limit-monitor.ts have n
- **What it is:** A Claude Code plugin (marketplace or `npm i -g oh-my-claude-sisyphus`) that layers multi-agent orchestration onto a single Claude Code session: 19 specialised agents, ~39 skills, 11 lifecycle hooks, natural-language "magic keyword" intake, a staged team pipeline (team-plan -> team-prd -> team-exec -> team-verify -> team-fix), a Ralph persistence loop (Stop-hook that refuses to let the session stop until a PRD's stories pass architect verification), a HUD statusline, and a separate `omc team` CLI that spawns real `claude`/`codex`/`gemini`/`grok`/`cursor-agent`/`agy` CLI processes as interactive tmux panes coordinated through `.omc/state/team/` files, heartbeat/mailbox/task-claim APIs, and an 
- **Mechanism:** Two runtimes. (1) IN-SESSION `/team`: the leader Claude session spawns N teammates with the Agent/Task tool using distinct `name`s into Claude Code's implicit native team (requires CLAUDE_CODE_EXPERIMENTAL_AGENT_TEAMS=1; skill says "Do not call TeamCreate" because 2.1.178+ removed it) — these are subagents/teammates of ONE session, coordinated via a shared task list (TodoWrite) and team messages; the skill prescribes leader watchdog rules ("If a task stays in_progress for more than 5 minutes without messages, send a status check", "10+ minutes -> reassign", "fails 2+ tasks, stop assigning") but they are prompt instructions executed by the leader model, not code. (2) `omc team` CLI (runtime-v2, "default-on", env OMC_RUNTIME_V2): spawns separate CLI processes in tmux panes (split-pane / new-window / detached session; cmux supported). For provider claude the argv is `claude --dangerously-sk
- **Performance evidence:** None published beyond marketing. README claims "Smart model routing saves 30-50% on tokens"; the project sites claim "Ship 3x Faster" and "3-5x speedup" (ohmyclaudecode.com / oh-my-claudecode.dev — egress-blocked here, quoted via search snippets). A third-party research page (rywalker.com, blocked; via search snippet) states "Independent benchmarks for these claims do not yet exist." docs/PERFORMA
- **Maturity / risk:** Very active but high-churn, effectively single-maintainer-led: repo created 2026-01-09, 232 releases by v4.14.6 (2026-06-09) and 250+ by v5.2.0 (2026-09-03); v5.0.0 (24 Aug 2026) "removes 17 legacy names outright" (ultrawork, swarm, pipeline, ultraqa, omc-teams, setup...) and the MCP team tools (omc_run_team_start/status/wait/cleanup) now return deprecation responses. The tmux team runtime has had repeated readiness/liveness regressions in the last three weeks: #3849 claude worker SIGKILLed ~3 s
- **Gap to NOSTROMO:** A persistent, job-independent supervisor loop over ALL sessions (Nostromo /tick every 10 min): OMC supervision exists only while an `omc team` job or `omc_run_t; Full hang taxonomy with automatic action: permission-prompt answering, busy-stuck three-stage handler, drifting detection, context-full `/compact` injection, ra; Doctrine-driven adjudication of worker pickers/questions (attack-large-work, no-shortcuts, two-strike reframe, pick-recommended); OMC forwards `question.request; A pty broker with server-side injection guards (controller-role refusal, paused, 60 s user-active window, ready gate), bearer-token auth and an audit log; OMC's; Multi-account Claude Max quota failover (credential hot-swap under Claude's lock); OMC reads one OAuth credential and only waits for reset.; Two-way Slack (mirror/ask/plan channels), remote web viewer, multi-host fleet console and inter-instance bus; OMC is outbound-notification only.
- **Effort to close gap (agent estimate):** Roughly 25-35 engineer-weeks to reach Nostromo's unattended-fleet behaviour on top of OMC. Reusable OMC primitives cover perhaps a quarter of the plumbing (tmux capture/send-keys with verify loops, per-provider idle-prompt regexes, heartbeat/restart/recovery-saga state machines, OAuth usage reader, rate-limit daemon, merge orchestrator, hook framework). New work: fleet-scoped persistent supervisor
- **Unique advantages over NOSTROMO:** Adoption and licence: ~39k stars, ~3.5k forks, 250+ releases, MIT, one-line marketplace/npm install — a large user base exercising the hooks/skills surface dail; Multi-harness workers: the same team can mix claude, codex, gemini, grok, cursor-agent and antigravity CLIs, each with provider-specific launch flags, readiness; In-session hook leverage Nostromo cannot reach from the pty: Stop-hook persistence (Ralph), PreCompact state preservation (notepad/modes/plan anchors survive co; Durable structured state contracts: PRD with frozen acceptance criteria and an amendment ledger, task files with claim/transition API, worker launch ack with at; Automatic per-worker git-worktree isolation with an auto-merge orchestrator (1 s HEAD watch, merge from a dedicated merger worktree, rebase fan-out, conflict ma
- **Adversarial verification:** reliability=high. [CONFIRMED] Licence is MIT; LICENSE reads 'Copyright (c) 2025 Yeachan Heo'. [CONFIRMED] Last activity 2026-09-03: commits page shows 'Commits on Sep 3, 2026' including merge of PR #3954 (release/v5.2.0); release v5.2.0 dated '03 [CORRECTED] Repo shows ~39k stars and ~3.5k forks on 2026-09-04 (README: '39k+ GitHub stars'); created 2026-01-09; 232 releases by v4.14.6 (2026-06-09), → Stars 39.0k, forks 3.5k, watchers 130 — confirmed on the repo page. README wording: it carries a live shields.io stars badge and the line '[Yeachan-Heo] — [oh-my-claudecode] (⭐ 39k)'; it does not literally say '39k+ GitH [CORRECTED] `omc team` launches multiple independent Claude Code processes: model-contract.ts gives provider claude the argv `claude --dangerously-skip- → Largely confirmed with two corrections. (1) Argv: src/team/model-contract.ts claude contract uses binary 'claude' and buildLaunchArgs returns ['--dangerously-skip-permissions', then CONDITIONALLY '--bare' when shouldUseC [CONFIRMED] In-session `/team` does NOT create independent sessions: the skill spawns teammates with the Agent/Task tool ('Do not call TeamCreate'; requ [CORRECTED] Automatic worker idle-nudging (30 s idle, max 3, text 'Continue working on your assigned task and report concrete progress (not ACK-only).') → Core claim confirmed: src/team/idle-nudge.ts ('Detects idle teammate panes during omc_run_team_wait polling and sends tmux send-keys continuation nudges.'; DEFAULT_NUDGE_CONFIG delayMs 30_000, maxCount 3, scanIntervalMs  [CORRECTED] No independent performance evidence exists: '3-5x speedup' and '30-50% token savings' are the project's own claims; docs/PERFORMANCE-MONITOR → '30-50%' confirmed as the project's own README claim ('Cost optimization - Smart model routing saves 30-50% on tokens', present at main and at v4.14.6). docs/PERFORMANCE-MONITORING.md confirmed to publish no benchmark da

#### Paseo (getpaseo/paseo)

- **URL:** https://github.com/getpaseo/paseo
- **Licence:** Apache-2.0 (LICENSE: "Copyright (c) 2025-present Mohamed Boudra ... licensed under the Apache License, Version 2.0"). Relicensed from AGPL-3.0-or-later: issue #2982 opened 2026-08-07 with a contributo
- **Status / last activity:** active — Most recent commit on main: "Commits on Sep 4, 2026" — "fix(app): keep long agent timelines smooth across autonomous turns" (boudra); 10 commits on Sep 2-4 alone incl. external contributors (#4283 col
- **Popularity:** 16.0k stars, 1.8k forks, 598 open issues on the GitHub repo page (2026-09-04). Trajectory per third-party snapshots: ~11.1k (Jul 2026) -> 14.8k -> 15.5k -> 16.0k. Four Show HN threads (Mar-Jun 2026; i
- **Supervisor:** human
- **Drives Claude Code:** Yes, as its first-class provider — but headless only. It requires the Claude Code CLI to be installed and logged in locally ("Paseo uses that existing installation and account when you start a Claude Code agent") and drives it through the Claude Agent SDK `query()`, so ~/.claude settings, skills, MCP servers and existing sessions (resume) carry over; supports plan/default/full-access modes, model 
- **BYO subscription:** Yes by design: "Paseo does not manage API keys", "Bring your own keys. Use your subsidized plans and first-party provider pricing", and public-docs/claude-code.md says "Claude Code usage in Paseo counts against your normal Claude plan limits." IMPORTANT CAVEAT: because Paseo drives Claude Code throu
- **What it is:** A self-hosted, multi-harness "control plane" for coding agents: a Node.js/TypeScript daemon (`@getpaseo/server`, port 6767) that launches already-installed agent CLIs (Claude Code, Codex, OpenCode, Pi natively; Copilot/Cursor/Gemini/40+ via ACP) as managed sessions inside project workspaces (local dir or managed git worktree), persists their timelines as JSON, and streams them over WebSocket to native iOS/Android/web (Expo), Electron desktop, CLI and a TypeScript SDK — locally, over SSH/Tailscale, or via a zero-knowledge E2E-encrypted relay. Agents get a Paseo MCP tool catalog (create_agent, send_agent_prompt, respond_to_permission, create_heartbeat, create_schedule, terminals, workspaces) s
- **Mechanism:** Daemon-client, SDK-driven (NOT pty-driven for agents). Each provider implements an `AgentClient` contract. Claude Code: `packages/server/src/server/agent/providers/claude/query.ts` does `import { query } from "@anthropic-ai/claude-agent-sdk"` and calls `launchQuery({...input, options: applyRuntimeSettingsToClaudeOptions(...)})`, overriding `spawnClaudeCodeProcess` (stdio piped, shell:false) — i.e. the SDK spawns the locally installed, already-authenticated `claude` binary in headless stream-json mode; Paseo merges its observation hooks into the user's hooks (`mergeClaudeHooks`), maps Claude modes plan/default/full-access, supports resume from `~/.claude/projects/{cwd}/{session-id}.jsonl`, sandbox settings, allow/ask/deny tool rules, fast mode. Codex via the Codex app-server; OpenCode via its SDK/server; Pi via local RPC; Copilot/Cursor/Gemini/40+ agents via the Agent Client Protocol over
- **Performance evidence:** No fleet-size, agents-per-daemon, throughput or case-study numbers are published. Internal engineering metrics only: docs/agent-stream-performance.md (2026-08, Expo web, local daemon, Claude Haiku) — daemon coalescer "<=1 message per 60ms per agent"; paced reveal moved frames-advancing-text from 6% to 87% and p95 gap between visible updates from 383 ms to 17 ms. WS backpressure: 8 MiB outbound hig
- **Maturity / risk:** Maturity: ~12 months old, very active (daily commits, releases every 1-3 days, v0.6.0 Aug 25 -> v0.7.2 Sep 2), broad platform coverage, real store apps, thoughtful security docs (E2E relay threat model, DNS-rebinding guard, semantic permissions, sandbox options) and an unusually rich internal docs/ tree. Risks: (1) effectively a solo maintainer (Mohamed Boudra) carrying 598 open issues and frequent breaking changes; CLAUDE.md itself warns the full test suite freezes the machine. (2) Reliability 
- **Gap to NOSTROMO:** Autonomous supervisor loop: a state-aware tick over every agent using SDK events (turn_completed/failed/canceled, attentionReason finished|error|permission, idl; Doctrine-driven adjudication: encoded rules for answering worker pickers/questions and resolving permission requests (attack-large-work, no-shortcuts, two-strik; Plan-driven fleet memory: one current-plan file as the definition of work, persistent per-worker status (ORCHESTRATOR_STATUS equivalent), per-tick JSONL decisio; Periodic deep audit: hourly plan-fidelity subagent fan-out with adversarial verification writing bias hints for the fast loop — nothing exists beyond one-shot /; Cross-worker coordination: file-level collision detection across clones sharing a git remote, git-push 'pull now' broadcast, queued/acked push bus — Paseo only ; Quota governance: multi-account credential failover, reset-countdown-aware scheduling, and fixing per-profile Claude usage (#3589 open, PR #4092 unmerged); plus
- **Effort to close gap (agent estimate):** Roughly 8-14 engineer-weeks to reach Nostromo-equivalent unattended-fleet behaviour on top of Paseo, rising to 10-18 if interactive-TUI (pty) supervision of Claude Code is required. Reasoning: Paseo already supplies the expensive plumbing (multi-harness drivers, typed turn/attention events, MCP tool catalog incl. respond_to_permission/send_agent_prompt, worktree workspaces, remote clients/relay, p
- **Unique advantages over NOSTROMO:** Multi-harness by design: Claude Code, Codex (app-server), OpenCode, Pi natively plus 40+ ACP agents (Copilot, Cursor, Gemini CLI, Hermes, Kimi, Qwen...) behind ; Structured, typed agent state instead of screen scraping: SDK-native turn events, normalised ToolCallDetail, attention states, JSON persistence with resume from; Remote reach: native iOS/Android store apps, web, Electron desktop, CLI; zero-knowledge E2E relay (self-hostable Elixir, ~23k concurrent WS in prod), SSH and Ta; Hub: event-driven dispatch from GitHub/Slack/Discord/Linear to enrolled daemons via version-controlled YAML workflows with idempotent executions, structured out; Adoption and licence: 16.0k stars, 1.8k forks, active external contributors, Apache-2.0, Docker image, skills-registry presence — versus a private Rust/Flutter 
- **Adversarial verification:** reliability=high. [CONFIRMED] Licence is Apache-2.0: LICENSE at main reads 'Copyright (c) 2025-present Mohamed Boudra ... licensed under the Apache License, Version 2.0'; [CONFIRMED] GitHub repo page showed 16.0k stars, 1.8k forks and 598 open issues on 2026-09-04 (third-party snapshots ~11.1k Jul 2026, 14.8k and 15.5k Au [CONFIRMED] Last activity: commits on main dated Sep 4, 2026 (e.g. 'fix(app): keep long agent timelines smooth across autonomous turns'); latest release [CONFIRMED] Paseo drives Claude Code headless through the Claude Agent SDK: packages/server/package.json depends on @anthropic-ai/claude-agent-sdk 0.3.2 [CONFIRMED] Paseo ships no autonomous supervisor or hang taxonomy: docs/agent-lifecycle.md describes no timeout, stuck detection or auto-recovery; permi [CONFIRMED] Paseo Hub is a separate Apache-2.0 repo (getpaseo/hub) usable hosted at hub.paseo.sh or self-hosted; a daemon holds exactly one Hub relation

#### Harness Remote (giuliastro/harness-remote) — plus brief on Happy (slopus/happy)

- **URL:** https://github.com/giuliastro/harness-remote
- **Licence:** Apache-2.0 (LICENSE file, Apache License Version 2.0, "Copyright 2026 Harness Remote contributors"). Happy: MIT ("Copyright (c) 2026 Happy Coder Contributors").
- **Status / last activity:** active — 2026-09-04 (merge of PR #361 on main; refactor commits Sep 3–4 by contributor Baylar55; issue #362 opened Sep 4). Latest release v3.0.1 on 2026-08-31, v3.0.0 on 2026-08-30. First commits 2026-02-07; n
- **Popularity:** 326 stars, 51 forks, 2 watchers (repo header and giuliastro profile page agree, 2026-09-04); 12 issues total (4 open, 8 closed) mostly maintainer-authored planning/audit issues, PR #361 from an extern
- **Supervisor:** human
- **Drives Claude Code:** Indirectly. It requires the `claude` CLI installed on PATH and logged in, but never touches the interactive TUI: the bridge spawns `@agentclientprotocol/claude-agent-acp@0.63.0` (Claude Agent SDK exposed over ACP stdio). Sessions are SDK sessions that remain "native" (listed via ACP session/list, resumable via session/resume/load, model selectable when the runtime advertises it, rename/delete/Stop
- **BYO subscription:** Yes. docs/DEPENDENCIES.md: users must provide existing `claude login` credentials or ANTHROPIC_API_KEY; "the bridge does not manage Claude credentials". README: "provider credentials; provider subscriptions ... remain on the machine that executes the work"; it is "not an API reseller or inference pr
- **What it is:** Harness Remote (formerly OpenCode Remote) is an Apache-2.0, local-first "native-session control plane": a Node.js machine daemon per box discovers the coding-agent CLIs installed there (Claude Code, Codex CLI, OpenCode, Oh My Pi, PI), wraps them over the Agent Client Protocol, and exposes a Machine → Project → Native Session model over HTTP/SSE with Basic Auth. Electron desktop (Win/macOS/Linux), a Capacitor Android app and a hosted PWA connect directly to each machine so a human can browse, create, resume, prompt, Stop, rename and hand off native sessions (with model selection and cross-harness lineage) from anywhere on the LAN/VPN — a remote-control and continuity layer, explicitly "not an
- **Mechanism:** Per machine, `npx github:giuliastro/harness-remote --host --port 4097 --username --password --root --cors` starts a Node >=20 machine daemon (`harness-remote-bridge` 0.1.7). The daemon registers ACP hosts by spawning adapter processes over stdio: Claude Code via `npx --yes --package=@agentclientprotocol/claude-agent-acp@0.63.0 claude-agent-acp` (wraps the Claude Agent SDK), Codex via codex-acp 1.1.14, PI via pi-acp 0.5.0, OMP via `omp acp`, plus a managed OpenCode HTTP/SSE host. Native sessions are discovered with ACP `session/list` (filtered by project directory under --root), resumed via `session/resume`/`load`, driven with `session/prompt`, stopped via native abort; tool-permission requests are auto-answered with `allow_once` (harness-profiles.js `permissionMode: "allow"`, acp-client.js picks allow_once > allow_always). A writer-claim set (claimedAcpSessions) enforces observe-vs-conti
- **Performance evidence:** None published. README/docs contain no benchmarks, fleet sizes, user counts or case studies. docs/V3_BACKEND_AUDIT_REAL_HARNESS_VALIDATION.md is a manual release-gate protocol (25+ OpenCode reconnect cycles, 10+ turn conversations per harness, Stop under network loss, daemon-restart resume) that states targets but records no results ("Do not use results from mocks as a substitute for this gate"). 
- **Maturity / risk:** Young and churning: first release 2026-02-08 as "OpenCode Remote" v1.0.0 (Android-only Capacitor client for OpenCode), renamed Harness Remote at v2.0.0 (2026-07-25), then a full "session-first" re-architecture to v3.0.0 on 2026-08-30 — three architecture generations in seven months, with the 2.x→3.x upgrade dropping saved server profiles (manual re-add) and TaskDesk 2.x code still in the tree. Bridge npm package is 0.1.7; Node >=20 with pinned third-party ACP adapters (claude-agent-acp 0.63.0) w
- **Gap to NOSTROMO:** Autonomous supervisor loop: a periodic tick that categorizes each session (idle / busy-stuck / permission prompt / drifting / context-full / rate-limit stall / ; Interactive-TUI control (D1): a pty broker with screen serializer, keystroke/control-key injection and a ready detector — Harness Remote only drives SDK session; Doctrine-driven adjudication (D4): an LLM-in-the-loop controller applying attack-large-work / no-shortcuts / two-strike / pick-recommended rules to worker picke; Cross-worker coordination (D5): git-remote-aware file collision detection, git-push 'pull now' broadcasts, a queued/acked push bus between sessions; Plan-driven operation (D6): a single MASTER_PLAN definition of work, persistent fleet-status memory, per-tick JSONL decision log, stop-when-plan-complete; Periodic deep audit (D7): plan-fidelity subagent fan-out with adversarial verification writing bias hints back to the fast loop
- **Effort to close gap (agent estimate):** Roughly 26–34 engineer-weeks for one senior engineer already fluent in Claude Code internals, building on top of HR's Node bridge: pty broker + screen serializer + ready detector 3–4 wks; supervisor tick loop with hang taxonomy and same-tick recovery actions 5–7 wks (the long tail is tuning categorization against real hangs — Nostromo's doctrine accreted over months of operator corrections and can
- **Unique advantages over NOSTROMO:** Multi-harness by design: Claude Code, Codex CLI, OpenCode, Oh My Pi and PI behind one ACP-based capability contract ('if a harness does not advertise a control,; Native session discovery/resume/handoff for sessions it did not spawn: browses each harness's own session index via ACP session/list, resumes via session/resume; Structured state instead of screen scraping: ACP session updates expose tool calls, todos and model catalogs as typed events; a disk-persisted idempotency ledge; Client reach: native Android app (Capacitor, APK/AAB shipped on every release), Electron desktop including Windows, and a hosted PWA — all connecting directly t; Apache-2.0 open source with a public GitHub Actions release pipeline, 51 forks and external contributors (refactor PRs, measured-latency issue reports) vs a pri
- **Adversarial verification:** reliability=high. [CONFIRMED] giuliastro/harness-remote is licensed Apache-2.0 (LICENSE file ends 'Copyright 2026 Harness Remote contributors'); slopus/happy is MIT [CONFIRMED] Last commit on main is 2026-09-04 (merge of PR #361); latest release v3.0.1 is 2026-08-31 and v3.0.0 is 2026-08-30; the repo has no 2025 com [CONFIRMED] Star count is 326 with 51 forks as of 2026-09-04 (repo header and the giuliastro profile page agree); Happy shows 23.6k stars and 2.0k forks [CONFIRMED] Claude Code is driven through `@agentclientprotocol/claude-agent-acp@0.63.0` (Claude Agent SDK over ACP stdio) spawned via npx, with harness [CONFIRMED] Harness Remote has no autonomous supervision: machine-daemon.js and task-run-controller.js contain no auto-continue, hang detection, watchdo [CONFIRMED] Multi-machine operation is each client connecting directly to each machine daemon over HTTP Basic Auth (no relay or central server, no in-pr [CONFIRMED] supervisor=human; status=active; last_activity=2026-09-04 (merge of PR #361 on main; refactor commits Sep 3–4 by contributor Baylar55; issue [CORRECTED] Happy: last commit 2026-09-02, release 1.2.2 on 2026-08-27 → Dates confirmed: slopus/happy commits page groups the latest commits under 'Commits on Sep 2, 2026' (three feat/fix(app) commits by Scoteezy, committed by bra1nDump), and 'Release version 1.2.2' sits under 'Commits on Au [CONFIRMED] works_with_claude_code_cli = Indirectly: requires the `claude` CLI installed on PATH and logged in, but never touches the interactive TUI; t

#### Claude Code first-party fleet surfaces (v2.1.260): Agent Teams, agent view / background sessions, cross-session messaging, Remote Control, Channels, /loop, /goal, dynamic workflows, usage-limit auto-continue

- **URL:** https://github.com/anthropics/claude-code (docs: https://code.claude.com/docs/en/)
- **Licence:** Proprietary. LICENSE.md is a single line: "© Anthropic PBC. All rights reserved. Use is subject to Anthropic's Commercial Terms of Service" (https://github.com/anthropics/claude-code/blob/main/LICENSE
- **Status / last activity:** active — 2026-09-03 — newest commit "chore: Update CHANGELOG.md and feed.xml" under the header "Commits on Sep 3, 2026" (https://github.com/anthropics/claude-code/commits/main); v2.1.260 published 03 Sep 23:48
- **Popularity:** 144.1k GitHub stars, 23.0k forks, 5k+ open issues, ~750 commits on main (repo is changelog/issues/plugins, not source) as of 2026-09-04. Near-daily releases (v2.1.246 on Aug 25 → v2.1.260 on Sep 3, 20
- **Supervisor:** human
- **Drives Claude Code:** It IS the Claude Code CLI — every surface is native to `claude` v2.1.260. Caveats for driving it as a fleet substrate: agent teams do not spawn in `-p`; auto-continue is "not offered at all" for background sessions and `-p` runs; `--bg` cannot be combined with `-p`; Remote Control and channels need a claude.ai login / Console key (not Bedrock, Vertex, Foundry, or a custom ANTHROPIC_BASE_URL); cros
- **BYO subscription:** Yes, entirely BYO: Pro, Max, Team, Enterprise subscription or Console API key / Bedrock / Vertex / Foundry. Plan gates: Remote Control = Pro/Max/Team/Enterprise only (API keys unsupported; Team/Enterprise off until an Owner enables it); channels = claude.ai or Console key, Team/Enterprise must set `
- **What it is:** Anthropic's proprietary Claude Code CLI (v2.1.260, 2026-09-03) and the multi-session surfaces it now ships natively: experimental Agent Teams (lead + teammates with mailbox files, shared task list and TeammateIdle/TaskCompleted veto hooks), research-preview agent view / background sessions (`claude --bg`, `claude agents --json`, attach/logs/respawn, a per-user supervisor daemon), cross-session messaging (ListAgents/SendMessage over per-session Unix sockets, notify_when_idle, hold/accept/refuse inbound controls), Remote Control (drive a local session from claude.ai or the mobile app, server mode with worktree spawning and capacity 32), Channels (Telegram/Discord/iMessage MCP push with optiona
- **Mechanism:** Not one product but a set of in-CLI surfaces. (1) Agent Teams (env-gated `CLAUDE_CODE_EXPERIMENTAL_AGENT_TEAMS=1`): a lead session spawns teammates via the Agent tool with a `name`; coordination through JSON mailbox files `~/.claude/teams/{team}/inboxes/{agent}.json` and a shared task list `~/.claude/tasks/{team}/` with file locking; TeammateIdle/TaskCreated/TaskCompleted hooks, exit code 2 vetoes idle/creation/completion. (2) Agent view: `claude --bg` dispatches a background session managed by a per-user supervisor daemon (`claude daemon status`), exposed via `claude agents [--json]`, `attach`, `logs`, `stop`, `respawn`, `rm`; display states Working / Needs input / Idle / Completed / Failed / Stopped (JSON `state`: working|blocked|done|failed|stopped, plus `waitingFor`: permission prompt | input needed | sandbox request | worker request | dialog open); daemon stops a finished, unattache
- **Performance evidence:** None published for unattended fleet supervision, throughput or fleet sizes. Documented caps/figures only: dynamic workflows 'Up to 16 concurrent agents', '1,000 agents total per run', 4,096 items per parallel()/pipeline(), 'Large workflow' warning at >25 agents or >1.5M projected tokens (https://code.claude.com/docs/en/workflows); Remote Control server default `--capacity 32` concurrent sessions (
- **Maturity / risk:** Core CLI is GA and extremely active (near-daily releases; 2.1.234 → 2.1.260 in ~5 weeks) with per-version behaviour notes in the docs. The fleet-relevant surfaces are explicitly pre-GA: agent teams 'experimental and disabled by default' with 'known limitations around session resumption, task coordination, and shutdown behavior' (TeamCreate/TeamDelete removed in v2.1.178; teammateDefaultModel removed in v2.1.234); agent view 'research preview'; channels 'research preview … flag syntax and protoco
- **Gap to NOSTROMO:** A fleet supervisor loop over independently launched sessions: nothing first-party polls `claude agents --json`/`claude logs`, classifies hang states (busy-stuck; Doctrine-driven auto-adjudication of pickers/permission prompts (attack-large-work, no-shortcuts, two-strike, pick-recommended): no API answers another session'; Byte-level screen capture and control-key injection (C-c/esc/enter) into interactive TUIs — not exposed; must be built as a pty broker.; Cross-clone file-collision detection, git-push 'pull now' broadcast and one-shot dedup — #76727 confirms no first-party guard; buildable on SendMessage + PreToo; Multi-account Claude Max quota tracking + credential failover — statusline gives per-session 5h/7d percentages only; no account swap.; Two-way Slack mirror/ask/plan channels — Slack is not on the channel allowlist; needs a custom channel via `--dangerously-load-development-channels`/org allowli
- **Effort to close gap (agent estimate):** Roughly 14–22 engineer-weeks to reach Nostromo's unattended-fleet behaviour on top of the first-party substrate, plus ongoing maintenance. Breakdown: headless-only fleet supervisor (daemon polling `claude agents --json` + `claude logs`, hang taxonomy, SendMessage/respawn actions, decision log, plan file, quota watcher reading statusline JSON) ≈ 6–8 weeks because the state/messaging APIs already ex
- **Unique advantages over NOSTROMO:** Zero-install, in-process keep-working primitives: Stop hook exit 2, TeammateIdle exit 2 and /goal's independent Haiku evaluator restart turns without a pty or e; Structured, first-party session state: `claude agents --json` (state, waitingFor, pid, sessionId), `claude logs/attach/respawn/stop/rm`, a supervisor daemon tha; Cross-session messaging with a real provenance/trust model: per-session OS-user-restricted Unix socket, own-child token, hold/accept/refuse by permission class,; Remote Control on all plans: phone/web steering of a local session with forwarded permission prompts and AskUserQuestion, remote /model and /effort, mobile push; Dynamic workflows: script-held orchestration up to 16 concurrent / 1,000 agents per run, resumable, prompt-cache-aware fan-out stagger, adversarial `/deep-resea
- **Adversarial verification:** reliability=high. [CONFIRMED] LICENSE.md in anthropics/claude-code is one line — '© Anthropic PBC. All rights reserved. Use is subject to Anthropic's Commercial Terms of  [CONFIRMED] Last activity 2026-09-03: commit 'chore: Update CHANGELOG.md and feed.xml' under 'Commits on Sep 3, 2026'; v2.1.260 released 2026-09-03 23:4 [CORRECTED] No first-party feature autonomously keeps an idle or Needs-input background session working: agent-view docs define Needs input as 'waiting  → All three quotations are verbatim-accurate (agent-view 'Read session state' table; 'The supervisor process' section: 'Finished and unattached for about an hour: the supervisor stops the process to free resources … Pin a  [CONFIRMED] Agent teams require CLAUDE_CODE_EXPERIMENTAL_AGENT_TEAMS=1, have 'One team per session' and 'No nested teams', teammates cannot approve perm [CONFIRMED] Automatic continue at usage-limit reset is 'on by default in interactive sessions signed in with a claude.ai subscription. Requires Claude C [CORRECTED] `--effort ultracode` is accepted from v2.1.203 ('Before v2.1.203, --effort ultracode printed Unknown --effort value ultracode'); CLAUDE_CODE → The literal statements hold, but two are incomplete. (a) model-config: 'Passing ultracode to the --effort flag or the Agent SDK effortLevel value requires Claude Code v2.1.203 or later. Before v2.1.203, --effort ultracod [CORRECTED] GitHub issue #75037 (opened 2026-07-06, open, v2.1.201) reports background sessions stopping 'within ~10 minutes of last activity' and a wor → #75037 confirmed: open, opened July 6, 2026, author eric-distyl-ai, v2.1.201 native macOS arm64, labels area:agent-view/bug/platform:macos, assigned @bogini; body says sessions stop 'frequently within about 10 minutes of

#### Anthropic terms & Claude Code legal/auth policy as they bear on Nostromo-style orchestration (Consumer Terms, Usage Policy, Claude Code legal-and-compliance page, Agent SDK auth docs)

- **URL:** https://code.claude.com/docs/en/legal-and-compliance
- **Licence:** Proprietary. anthropics/claude-code LICENSE.md reads in full: "© Anthropic PBC. All rights reserved. Use is subject to Anthropic's Commercial Terms of Service." The legal-and-compliance doc says Free/
- **Status / last activity:** active — Legal-and-compliance doc page is undated (live 2026-09-04). anthropics/claude-code repo: last commit "Commits on Sep 3, 2026" (chore: Update CHANGELOG.md and feed.xml). Most recent enforcement event r
- **Popularity:** n/a
- **Supervisor:** none
- **Drives Claude Code:** Yes by definition — the terms are about Claude Code itself. Permitted: a subscriber running the unmodified `claude` binary (interactive, `-p`, `--bg`, `claude setup-token`/CLAUDE_CODE_OAUTH_TOKEN in scripts) under their own Pro/Max login; hooks, `/config key=value`, `/model`, `/effort` are all documented first-party surfaces. Constrained: `--bare -p` never uses the subscription (API key required);
- **BYO subscription:** Permitted for the subscriber's own use of the unmodified binary, with the caveat that "Advertised usage limits for Pro and Max plans assume ordinary, individual usage". Not permitted: third-party developers offering Claude.ai login, routing through Free/Pro/Max credentials "on behalf of their users"
- **Mechanism:** Not a tool but a legal/enforcement regime. PRIMARY TEXT (code.claude.com/docs/en/legal-and-compliance, "Authentication and credential use"): "OAuth authentication is intended exclusively for purchasers of Claude Free, Pro, Max, Team, and Enterprise subscription plans and is designed to support ordinary use of Claude Code and other native Anthropic applications." / "Developers building products or services that interact with Claude's capabilities, including those using the Agent SDK, should use API key authentication ... Anthropic does not permit third-party developers to offer Claude.ai login into their own applications, or to route requests through Free, Pro, or Max plan credentials on behalf of their users. Moreover, developers may not collect, store, or intermediate Claude.ai credentials or session tokens — sign-in to a Claude account must complete through Anthropic's own flow." / Car
- **Performance evidence:** None published that bears on the terms. The only quantitative data on the reachable pages is the costs page's enterprise figure ("average cost is around $13 per developer per active day and $150-250 per developer per month, with costs remaining below $30 per active day for 90% of users") and the agent-view statement that parallel background sessions scale quota consumption linearly. No published f
- **Maturity / risk:** The policy is mature and actively enforced server-side, and enforcement is explicitly discretionary ("may do so without prior notice"). Evidence trail (community, dated): credential scoping 400 since 2025-11-20 (#12021); OpenCode+Max 401 wave 2026-01-09 (#17118); the same 400 surfacing inside Claude Code 2026-02-10 (#24690) — the only February-2026 datum found, so a "February 2026 terms change" is NOT supported by anything I could read; system-prompt identity requirement for OAuth 2026-03-29 (#4
- **Gap to NOSTROMO:** Nothing in the terms or first-party docs supplies Nostromo's hang taxonomy, never-idle policy, doctrine-driven picker adjudication, plan-fidelity audits, or cro; To stay inside the sanctioned envelope Nostromo would have to drop or gate the multi-account credential hot-swap (D8) and replace it with the sanctioned overflo; Replace the undocumented OAuth usage endpoint with documented signals (`/usage` plan bars, `rate_limits` status-line fields, `system/api_retry` `rate_limit` eve; Add a guard that headless workers never inherit ANTHROPIC_API_KEY/ANTHROPIC_AUTH_TOKEN unintentionally (authentication precedence puts them above the subscripti; Audit every worker-facing system-prompt/`--append-system-prompt` and CLAUDE.md injection for harness identifiers (repo URLs, product names) that the prompt-cont; Obtain written clarification from Anthropic (the legal page invites "contact sales" for permitted-authentication questions) on whether a subscriber automating t
- **Effort to close gap (agent estimate):** Roughly 2–4 engineer-weeks of Nostromo changes to bring it inside the clearly sanctioned envelope, not counting legal/sales clarification: ~0.5 wk to disable automatic account failover and surface usage-credit overflow instead; ~1 wk to move the ACCOUNTS/USAGE panel off the undocumented OAuth endpoint onto `/usage`/status-line/stream-json rate-limit signals; ~0.5 wk for an env-hygiene guard on hea
- **Unique advantages over NOSTROMO:** Authoritative: the legal-and-compliance page is the operative text Anthropic enforces server-side, so aligning with it removes the single largest existential ri; First-party autonomy now covers slices of Nostromo's D3/D8 on-subscription and inside the rules: auto-continue when a claude.ai usage limit resets (v2.1.234+, r; A sanctioned overflow path exists — usage credits ('extra usage') with per-month spend limits — which is legal where multi-account rotation is at best unaddress; Explicit permission for hosted/unmodified-binary use means a per-slot `claude` in a pty is on firmer ground than any reimplemented client; the classifier keys o; Documented per-directory credential isolation (CLAUDE_CONFIG_DIR) and `forceLoginMethod`/`forceLoginOrgUUID` managed settings give a compliant way to pin each p
- **Adversarial verification:** reliability=medium. [CONFIRMED] The Claude Code legal-and-compliance page states, as of 2026-09-04, that OAuth is "intended exclusively for purchasers of Claude Free, Pro,  [CONFIRMED] The same page carves out that nothing "prevent[s] an end user from signing in to the unmodified Claude Code binary with their own Claude sub [CONFIRMED] The Agent SDK overview and quickstart carry the note "Unless previously approved, Anthropic does not allow third party developers to offer c [REFUTED] No primary-source evidence of a February-2026 terms change exists; the community-dated change is 2026-04-04, when users began receiving "Thi → Two parts are wrong. (1) A February-2026 change to an Anthropic primary source DOES exist: the daily docs mirror ericbuess/claude-code-docs recorded a solo update to legal-and-compliance.md on 2026-02-18 (commit ae3cb9e, [CONFIRMED] Claude Code docs state that `claude -p` without `--bare` uses the stored subscription login, that `CLAUDE_CODE_OAUTH_TOKEN` "authenticates w [CONFIRMED] anthropics/claude-code LICENSE.md reads "© Anthropic PBC. All rights reserved. Use is subject to Anthropic's Commercial Terms of Service.";  [CONFIRMED] The Consumer Terms, Usage Policy and Commercial Terms pages on anthropic.com/claude.com (and all archive mirrors tried) were unreachable fro

#### Gas City (gastownhall/gascity)

- **URL:** https://github.com/gastownhall/gascity
- **Licence:** MIT ("Copyright (c) 2026 Gas City Contributors") — https://github.com/gastownhall/gascity/blob/main/LICENSE
- **Status / last activity:** active — 2026-09-04 — eight commits merged that day (#5991, #6009, #5924, #5937, #5994, #5989, #5276, #5935) under "Commits on Sep 4, 2026" headers; latest tagged release v1.4.1 on 2026-08-15 (GitHub shows "15
- **Popularity:** ~1,220 stars, 391 forks, 703 open issues, ~5,895 commits (2026-09-04); gastownhall org has 563 followers; sibling repos gascity-packs 84 stars / 80 forks, gascity-dashboard; lineage projects Gas Town 
- **Supervisor:** rules
- **Drives Claude Code:** Yes, as the default harness: `gc init` offers Claude Code first and the quickstart routes work with `gc sling claude "..."`. Claude Code runs as the interactive TUI inside tmux (issue #5954: "interactive TUI in tmux, using send-keys ... and capture-pane"); the builtin `claude` preset renders option_defaults into CLI flags (#5185: --dangerously-skip-permissions, --effort max; #4602: --permission-mo
- **BYO subscription:** Yes. FAQ: "Agents run under the logins or API keys you already have" and "the only spend is the model usage of the agents you run, billed through the harness credentials you already use"; harness recipes: if the CLI "already finds its credentials in the environment (your normal login or *_API_KEY), 
- **What it is:** Gas City is a Go "orchestration-builder SDK for multi-agent coding workflows": a single `gc` binary plus a machine-wide supervisor that runs a declarative city (`city.toml`) of agents, rigs (external git repos), formulas (TOML workflow templates), orders (triggered dispatch) and packs. All work — tasks, mail, sessions, convoys — is a "bead" in a Beads/Dolt-backed store; a Go controller reconciles the configured agent set against live sessions every tick. It is the successor to Steve Yegge's Gas Town: the FAQ calls it "the platform that Gas Town's machinery was extracted into" with "zero roles" hardcoded (mayor/witness/deacon/refinery/polecat become the optional `gastown` pack). Built primari
- **Mechanism:** A long-running Go controller (`controllerLoop`, default 30 s `patrol_interval`, also fires on fsnotify config change) performs per tick: config reload → build desired agent list (pool `scale_check`/`work_query` shell probes clamped to min/max_active_sessions) → reconcile running sessions to desired state (start missing, stop orphans, restart config-drifted via SHA-256 fingerprint, adopt live sessions found on restart) → wisp GC → order dispatch (cooldown/cron/condition/event triggers). Health patrol is Erlang/OTP-style "let it crash": `idle_timeout` kills+restarts inactive sessions (`session.idle_killed`), a sliding-window crash tracker (`max_restarts`=5 per `restart_window`=1h) quarantines crash-loopers, `sleep_after_idle`/`wake_mode` park named sessions. Agents run in runtime providers — tmux (primary interactive; Claude Code TUI launched with provider option_defaults such as --dangero
- **Performance evidence:** No published throughput benchmarks, case studies or user counts. Marketing copy (gascity.com/about, seen only via a search snippet — the domain is egress-blocked) claims it "can run hundreds of concurrent agents"; the Gas Town README claims comfortable scaling to 20-30 agents. The only hard fleet numbers are in issues: #5886 reproduces ~40 pool agents with a 569-item ready queue producing 18-23 co
- **Maturity / risk:** Post-1.0 (v1.0 ~May 2026; v1.4.1 on 2026-08-15) but churning hard: 753 commits since the last tag, an "Edge" rolling build, and the tutorial says "best practice right now is to build your own gc binary from HEAD". 703 open issues, with a burst of P1 "core workflow broken" bugs filed 2026-09-01..03 (#5987 storage beads diverge, #5983 crash-recovery re-serves finished work forever, #5979 nudge frame closes storage engine, #5973 session reset aborts, #5970 work-query starvation, #5954 nudge confirm
- **Gap to NOSTROMO:** Stall/hang taxonomy for alive-but-stuck interactive sessions (busy-stuck spinner, buffered-unsubmitted text, context-full needing /compact, generic permission/o; An AI/doctrine adjudicator that answers worker pickers and questions automatically (attack-large-work, no-shortcuts, two-strike, pick-recommended) — today decis; Claude Max 5h/weekly quota tracking with reset countdowns and multi-account credential failover (#19 open since Mar 2026) plus jittered backoff/THROTTLED state ; Server-side injection guards: user-active window after a human keystroke, controller-role refusal, ready gate — nudges currently land on busy/attached panes (#5; File-level collision detection across clones sharing a git remote and a git-push 'pull now' broadcast; today coordination is pull-based via beads and a best-eff; Periodic plan-fidelity audit with adversarial verification that writes per-worker bias hints back into the fast loop.
- **Effort to close gap (agent estimate):** Roughly 12-16 engineer-weeks to reach Nostromo's unattended-fleet behaviour on top of Gas City, assuming a Go engineer comfortable with the provider/reconciler code: stall taxonomy + screen-diff liveness on the tmux provider (2-3 wk), a controller-side AI adjudicator (an order/formula that reads the pane, applies doctrine rules and nudges the answer) (2-3 wk), Claude Max usage-window tracking + ac
- **Unique advantages over NOSTROMO:** Durable work ledger: every task/mail/session/convoy is a bead in a Dolt/Beads store, so work survives both agent and orchestrator crashes and a restarted superv; Declarative desired-state reconciliation (Erlang/OTP supervisor model) with crash-loop quarantine, config-drift fingerprint repair and demand-driven pool auto-s; Sixteen built-in harnesses (Claude Code, Codex, Gemini, Cursor, Copilot, AMP, OpenCode, Kimi, Grok…) and six runtime providers (tmux, subprocess, exec, ACP, Kub; Typed OpenAPI 3.1 HTTP+SSE control plane with generated clients, a web dashboard, hosted service login and a remote-hardened mode with ed25519 signed write gran; Reusable workflow layer: formulas/molecules, orders with cron/event triggers, review-quorum and bounded convergence loops, and an ecosystem of packs (gastown, S
- **Adversarial verification:** reliability=high. [CONFIRMED] 1. Licence is MIT: LICENSE reads 'Copyright (c) 2026 Gas City Contributors'. [CONFIRMED] 2a. Last activity 2026-09-04 with eight commits that day (#5991, #6009, #5924, #5937, #5994, #5989, #5276, #5935). [CONFIRMED] 2b. Latest release v1.4.1 dated 15 Aug 2026 with 753 commits on main since. [CORRECTED] 2c. ~5,895 commits, ~1,220 stars, 391 forks, 703 open issues as of 2026-09-04. → Repo page (2026-09-04) shows 5,896 commits on main (one more than claimed), 391 forks, 703 open issues, 491 open PRs — all consistent. Stars display only as the rounded '1.2k'; the exact ~1,220 could not be verified beca [CONFIRMED] 3a. Gas Town (gastownhall/gastown, 17.9k stars) has had no commit since 2026-07-23, is not archived and shows no deprecation banner. [CONFIRMED] 3b. Yegge's 2026-08-04 quote: 'Gas Town effectively burned down… 4.7 was the final straw'. [CONFIRMED] 3c. Gas City's FAQ calls itself 'the platform that Gas Town's machinery was extracted into' with 'zero roles' hardcoded. [CONFIRMED] 4a. Unattended supervision is a deterministic Go controller on a 30 s tick with idle_timeout kill/restart, max_restarts=5 per 1 h quarantine [CORRECTED] 4b. The engdocs explicitly state no stall detection for hung sessions and no agent-to-controller question/answer protocol; questions go to t → No such explicit statement exists in controller.md, health-patrol.md, session.md, messaging.md, nine-concepts.md, glossary.md or index.md. health-patrol.md's Known Limitations list is: no cascading restarts; in-memory cr [CONFIRMED] 5a. Claude Code is driven as an interactive TUI inside tmux via send-keys/capture-pane with flags rendered from option_defaults (--dangerous [CONFIRMED] 5b. Claude Code 2.1.259 broke nudge submit-confirm (#5954, open P1) and 2.1.170 rejected the emitted --permission-mode (#4602, fixed). [CORRECTED] 6. Quota handling is limited to transcript-based cost reporting (`gc costs`, PR #5924) and rate-limit-screen sleep (#1400); multi-account ro → Substance confirmed, one misattribution: `gc costs` exists (cli.md: 'Aggregate recorded usage facts (model tokens and compute wall-seconds) by run… Reads .gc/usage.jsonl (the local usage sink)'; reader cmd/gc/cmd_costs.g

#### agent-deck

- **URL:** https://github.com/asheshgoplani/agent-deck
- **Licence:** MIT (LICENSE: "Copyright (c) 2025 Ashesh Goplani")
- **Status / last activity:** active — Last commit to main 2026-08-24 (#1952 "feat(remote): pull cross-machine completions with `agent-deck remote drain`", header "Commits on Aug 24, 2026"); latest release v1.15.0 on 2026-08-23 (CHANGELOG 
- **Popularity:** n/a
- **Supervisor:** ai+rules
- **Drives Claude Code:** Yes — Claude Code is the primary target. Sessions run the interactive `claude` TUI inside tmux; `[claude].dangerous_mode` adds `--dangerously-skip-permissions`, `[claude].auto_mode` adds `--permission-mode auto`; per-group/per-conductor `config_dir`, `model`, `command`, `env`, `mcps`, `skills`, `plugins`; conductor setup writes a `.claude/settings.json` allow-list so its own `agent-deck status/lis
- **BYO subscription:** Yes — uses the operator's own Claude Code login(s). Accounts are profiles with their own `CLAUDE_CONFIG_DIR` (`[profiles.<name>.claude].config_dir`, `agent-deck accounts`, `launch --account`); the `credrefresh` daemon keep-warms each profile's OAuth `.credentials.json` under Claude's own lockfile; t
- **Mechanism:** Go single binary (Bubble Tea TUI) that owns every agent session as a tmux session. Status is hook-driven: it installs 7 Claude Code hooks per config_dir (SessionStart, UserPromptSubmit, Stop, PermissionRequest, Notification matcher `permission_prompt|elicitation_dialog`, SessionEnd, PreCompact -> `agent-deck hook-handler`) writing `~/.agent-deck/hooks/{id}.json`; when hooks are stale (>2 min) it falls back to tmux pane title/content sniffing ("esc to interrupt" -> running, "❯" -> idle, "Do you want to"/numbered options -> waiting, "Please run /login" -> auth_401 substate, usage-limit substate from the transcript). Supervision is an LLM "conductor" — an ordinary Claude/Codex/Hermes session in its own tmux pane — woken every 15 minutes by a systemd/launchd timer running `heartbeat.sh` (`agent-deck -p <profile> session send <conductor> "[HEARTBEAT] Check sessions in your group… auto-respond
- **Performance evidence:** None published for fleet throughput or supervised-session counts. Claims: MCP socket pooling "85-90% memory reduction" (README); CI perf-budget suite (n=11 trimmed mean, PERF_BUDGET_MULTIPLIER=2.0, merge-blocking `perf-smoke.yml`) with no public results; full Go suite ~6 min 30 s with race detector (RESULTS.md); 229-capability user-level verification checklist; watchdog test file has 94 test funct
- **Maturity / risk:** Fast-moving, single-maintainer project: 2,889 commits, v1.15.0, near-weekly releases, sole CODEOWNER @asheshgoplani, README "looking for co-maintainers"; heavy AI-assisted development (AI-fleet PR intake, 'autopilot' daily merge log) and 45 internal packages plus Python side-daemons (bridge.py aiogram/Slack, watchdog.py, `pip install --user` at setup). Open issues from the last 10 days hit exactly the paths an unattended fleet depends on: v1.15.0 regression where `session send` leaves text unsub
- **Gap to NOSTROMO:** Never-idle, plan-driven dispatch: conductor only reacts to `waiting`/completions on a 15-min heartbeat; idle is a terminal state — no MASTER_PLAN semantics, nex; Hang taxonomy with actions: no context-full -> /compact, no rate-limit-stall resubmit, usage-limit is detected but nothing waits/re-kicks, busy-stuck is only th; Doctrine adjudication: POLICY.md escalates design decisions and 'which approach?' pickers by default — the opposite of attack-large-work/no-shortcuts/pick-recom; Quota governance: no Claude Max 5h/weekly utilization or reset countdown, no automatic credential failover (`switch-account` is manual and restarts the session;; Cross-clone git coordination: no file-level collision detection across clones sharing a remote and no git-push 'pull now' broadcast.; Periodic deep audit: no plan-fidelity subagent fan-out, adversarial verification or bias hints fed back to the fast loop.
- **Effort to close gap (agent estimate):** Roughly 10-16 engineer-weeks to reach Nostromo's unattended-fleet behaviour on top of agent-deck: supervisor-loop rewrite with plan-driven dispatch, hang taxonomy actions, control-key injection API and decision log ~3-4 wk; doctrine/adjudication rules plus tag and provenance discipline (mostly policy text + tests) ~2 wk; Max usage polling + credential hot-swap under Claude's lock + auto-failover ~
- **Unique advantages over NOSTROMO:** Heterogeneous fleet: one supervisor for Claude Code, Codex, Gemini, OpenCode, Cursor, Hermes, DeepSeek harness and Aider, with per-tool hooks and status adapter; Pull-based durable child->parent signalling: per-parent inbox/outbox with 90 s + 2 h output-hash dedup, dead-letter, Stop-hook `decision:block` injection, `addi; Composer safety grounded in raw ANSI: ghost-text/prompt-suggestion detection via the SGR dim attribute (the exact indistinguishability Nostromo hit with plain-t; Remote breadth: two-way Telegram/Slack/Discord bridge, GitHub-HMAC/ntfy/webhook watchers, web PTY terminal + Command Center + Web Push, SSH remotes with cross-m; Cost governance: daily/weekly/monthly/per-group/per-session budgets (warn 80%, stop 100%) and a cost dashboard across 15 models.

#### Omnigent (omnigent-ai/omnigent)

- **URL:** https://github.com/omnigent-ai/omnigent
- **Licence:** Apache-2.0 (LICENSE file: "Apache License, Version 2.0, January 2004")
- **Status / last activity:** active — 2026-09-04 — latest commits on `main` dated "Sep 4, 2026" (e.g. "feat(extensions): Canvas extension…", "feat(host): add `omnigent host reset-id`…", "fix(cli): bake os_env into generic ACP harness laun
- **Popularity:** 9,687 GitHub stars, ~1.5k forks, 461 open issues, 729 PRs, 3,334 commits (2026-09-04); Databricks-backed with a multi-engineer core team plus bot-driven issue resolution; covered by the Databricks blo
- **Supervisor:** ai+rules
- **Drives Claude Code:** Yes, first-class. `omnigent claude` wraps the real `claude` CLI in tmux (claude-native) reusing the user's existing login; `claude-sdk` drives Claude headless in-process; v0.12.0 imports existing local Claude Code sessions; v0.11.0 added live Claude Code permission-mode switching (Manual/Auto/Accept edits/Plan, shift+tab or settings); Polly's primary implementer is a claude-native sub-agent. Cavea
- **BYO subscription:** Yes. README lists credential types including "A Claude Pro/Max or ChatGPT plan, via the official `claude` / `codex` CLIs"; claude-native reuses the local `claude` login (issue #4889 notes `.credentials.json` is made readable inside the CLI's sandbox — flagged as an exposure risk, open). Also support
- **What it is:** A Databricks-originated, Apache-2.0 "meta-harness" PRODUCT (server + runner + web/desktop/iOS UI + CLI) that is also a FRAMEWORK (agent YAML spec, Python policy SDK, harness plugin SDK). It puts one control plane over many coding agents — Claude Code, Codex, Cursor, OpenCode, Hermes, Pi, Antigravity, Kiro, Qwen, Kimi, Copilot, Goose, Devin/Grok Build via ACP — so teams can run them from terminal/browser/phone, share/co-drive sessions, enforce server-side policies (ALLOW/DENY/ASK), sandbox them (bwrap/seatbelt + L7 egress proxy), run them on registered remote hosts or cloud sandboxes, and schedule automations. "Polly" is an EXAMPLE agent (examples/polly) — a claude-sdk "tech lead" that writes
- **Mechanism:** Two ways to drive Claude Code. (1) `claude-native` (`omnigent claude`, and Polly's `claude_code` sub-agent): launches the REAL `claude` binary inside a private tmux server (omnigent/inner/terminal.py — `new-session -d`, `send-keys -l` chunked ≤1024 chars, `capture-pane -p -e` polled every 1.0 s, an `_IdleDetector` that fires once when the screen is unchanged for 10 s or a marker substring such as "Press enter to confirm or esc to cancel" / "1. Yes" appears; ~160 tmux-specific call sites per issue #2003), optionally wrapped in bwrap (Linux) / seatbelt (macOS) plus a parent-side L7 egress proxy. It installs Claude Code hooks (SessionStart, PermissionRequest, PreToolUse[AskUserQuestion], PostToolUse, UserPromptSubmit, Stop/StopFailure) that POST over HTTP to the Omnigent server for policy evaluation / elicitation (PermissionRequest timeout 86,400 s; AskUserQuestion mirrored to the web with 
- **Performance evidence:** None published in the benchmark sense — no throughput, latency, fleet-size or success-rate numbers; `docs/harness-bench-design.md` is a capability-CONFORMANCE bench (SUPPORTED/UNSUPPORTED/PARTIAL/DRIFT verdicts, e.g. "kiro-native streaming: Declared SUPPORTED, observed 0 deltas"), not a performance benchmark. Proxies only: 9,687 stars / ~1.5k forks / 3,334 commits / 461 open issues / 729 PRs on 20
- **Maturity / risk:** Very young but heavily staffed: public releases only since v0.2.0 (2026-06-19), open-sourced by Databricks ~2026-06-13, 12 minor releases in ~11 weeks with breaking changes in v0.12.0, 34 commits in the last two days, bot-authored fixes (omni-resolve-agent[bot]) — i.e. a fast-moving platform, not a stable dependency. Open-issue load is high (461) and several are directly relevant to unattended use: P0 codex-native runs outside the bwrap sandbox / egress rules are a no-op (#5693, open); P1 pendin
- **Gap to NOSTROMO:** A periodic supervisor tick with a hang taxonomy (idle / busy-stuck / permission prompt / drifting / context-full / rate-limit stall / usage cap) that ACTS: Poll; Autonomous adjudication of worker questions and pickers under encoded doctrine (attack-large-work, no-shortcuts, two-strike reframe, pick-recommended): today As; Claude Max quota governance: per-account 5h/weekly window tracking, reset countdowns, multi-account credential failover, and auto-revive at reset — Omnigent tra; Cross-clone coordination: file-level collision detection across clones sharing a git remote, git-push 'pull now' broadcasts, and a worker-targeted push bus with; Plan-driven operation: one current plan file as the definition of work, persistent fleet-status memory, per-tick decision log, and a stop-when-plan-complete ora; Periodic deep plan-fidelity audit (subagent fan-out with adversarial verify) feeding bias hints back into the fast loop — cross-vendor review exists only per di
- **Effort to close gap (agent estimate):** Roughly 11–17 engineer-weeks to reach Nostromo's unattended-fleet behaviour ON TOP of Omnigent, assuming you build inside it rather than beside it. Omnigent already supplies the expensive substrate (tmux pty wrapper with idle/marker detection, Claude Code hook bridge, transcript forwarder, server + inbox + multi-host, policy engine, Slack approvals), so the work is mostly a new supervisor layer: (
- **Unique advantages over NOSTROMO:** Multi-vendor by design: one control plane over Claude Code, Codex, Cursor, OpenCode, Hermes, Pi, Antigravity, Kiro, Qwen, Kimi, Copilot, Goose and any ACP agent; Cross-vendor adversarial review baked into the orchestrator: every implementer diff is reviewed by a different model vendor that sees only the diff + acceptance; Server-side policy engine with three stacking levels (admin/agent/session) and rich built-ins: cost_budget, user_daily_cost_budget, max_tool_calls_per_session, ; OS-level sandboxing of each agent terminal (bwrap on Linux, seatbelt on macOS) with an L7 egress proxy and secretless credential proxy, plus pluggable cloud san; Team/multi-user product features: built-in accounts or OIDC, invite links, share a live session by URL, co-drive, fork conversations, inline code comments route

#### Orca (stablyai/orca) — with cmux and Superset cross-check

- **URL:** https://github.com/stablyai/orca
- **Licence:** MIT (LICENSE: "MIT License", "Copyright (c) 2026 Lovecast Inc." — Stably AI's legal entity; GitHub API license.spdx_id=MIT). Cross-check: cmux = GPL-3.0-or-later with separate Manaflow commercial term
- **Status / last activity:** active — 2026-09-04 (GitHub API pushed_at 2026-09-04T17:27:00Z; release v1.4.197 published 2026-09-04T04:14:54Z per releases.atom; 15+ commits that day). cmux: last commit 2026-09-04, Nightly release 2026-09-0
- **Popularity:** 61,574 stars, 4,127 forks, 120 watchers, ~2.5k open issues + ~2.7k open PRs (API open_issues_count 5,268) as of 2026-09-04; ~10k stars/month since the 2026-03-17 first commit; READMEs in 6 languages, 
- **Supervisor:** ai+rules
- **Drives Claude Code:** Yes, first-class: Claude Code is a named supported agent; Orca installs managed hooks into Claude's settings for status (src/main/agent-hooks/*claude*), decodes Claude transcripts for its Chat UI, relaunches hibernated sessions with `claude --resume`, manages multiple Claude accounts (src/main/claude-accounts, `orca account add --agent claude` on headless hosts) and reads Claude usage/rate-limit w
- **BYO subscription:** Yes. README/description: "Run any coding agent with your own subscription"; account switcher hot-swaps Claude/Codex/Grok logins without re-auth and shows their rate-limit windows read from local state (no API calls). The app is free; no Orca-side paywall or hosted inference. Cross-check: cmux and Su
- **What it is:** An Electron desktop "Agent Development Environment" from Stably AI (YC-backed, ~4 people, SF; founders Jinjing Liang and Neil Parker) that runs many CLI coding agents (Claude Code, Codex, OpenCode, Pi, Cursor, Copilot, Grok, Gemini, 30+) side by side, each in its own git worktree, with Ghostty-class WebGL terminals, an embedded Chromium browser (Design Mode, computer use), diff annotation, GitHub/Linear panels, an Agent Dashboard kanban of Needs You / Working / Done / Idle agents, Claude/Codex account switcher + usage meters, scheduled automations, native iOS/Android companion apps via a Stably-hosted relay, headless `orca serve` remote hosts, SSH worktrees, and an opt-in CLI "orchestration"
- **Mechanism:** Human-driven multiplexer by default, with an opt-in agent-drivable control plane. (1) Pty ownership: every agent runs in an Orca-owned node-pty inside the Electron main process / background daemon; the `orca` CLI exposes `terminal read`, `terminal send --text … --enter`, and `terminal wait --for tui-idle --timeout-ms` so a human or an agent can read screens and type into any pane. (2) Attention detection: Orca installs managed hooks into each agent's config (src/main/agent-hooks: Claude, Codex, Copilot, Cursor, Gemini, Grok, Droid, Amp; lock-guarded settings writes, remote installers) and watches the OSC title sequence; the working→idle transition fires an "agent finished" notification and the Agent Dashboard buckets agents as Needs You / Working / Done / Idle; Superset and cmux use the same hook/OSC approach. (3) Orchestration (skill-guides/orchestration.md): a coordinator — explicitly 
- **Performance evidence:** none published (no throughput, benchmark, or fleet-size measurements). Adoption proxies only: GitHub API 61,574 stars / 4,127 forks / 120 watchers on 2026-09-04 from a first commit on 2026-03-17 (third-party trackers cite ~53k by late Aug ≈ 10k stars/month, +929/day on Aug 24); README carries an auto-updated total-downloads SVG badge (number not readable as text); marketing copy is "fan one prompt
- **Maturity / risk:** Very young (5.5 months) but extremely active: daily releases (v1.4.197), ~15 commits/day, 4-person YC team, ~2.5k open issues and ~2.7k open PRs (API open_issues_count 5,268). The pieces relevant to unattended operation are the least mature: the orchestration dispatch/inject path has a chain of P0 bugs on prompt delivery and stall detection (#7748 Jul 7 closed; #13488 Aug 10, #16095 Aug 23, #17066 Aug 28, #18368 Sep 3 all open; v1.4.192's 'stop reporting delivered prompts as stalled' did not hol
- **Gap to NOSTROMO:** A periodic autonomous supervisor (/tick-style loop) that reads every pane and ACTS without a human — Orca's coordinator is a user-run session that polls `check ; A hang taxonomy (idle / busy-stuck / permission prompt / drifting / context-full / rate-limit stall / usage cap) with per-state recovery — Orca has only a 30 s ; Doctrine-driven adjudication of worker pickers/questions (attack-large-work, no-shortcuts, two-strike reframe, pick-recommended) — nothing comparable exists.; Server-side injection guards: controller-role refusal, paused, user-active window after a human keystroke, ready gate — Orca has tab-authority checks and revoca; Multi-account quota failover: Orca shows Claude/Codex 5h+weekly meters and hot-swaps accounts, but the swap is manual.; Cross-clone coordination: file-level collision detection across clones sharing a remote, git-push 'pull now' broadcast, ack'd push bus with queue/replay.
- **Effort to close gap (agent estimate):** Roughly 12–18 engineer-weeks to reach Nostromo's unattended-fleet behaviour on top of Orca, assuming Orca's dispatch bugs get fixed upstream. Reasoning: Orca already supplies the expensive substrate (pty ownership, per-pane read/write/wait CLI, hook-based status, persistent Run/Task/Dispatch store, multi-account usage meters, headless serve, mobile), so most of the gap is controller-side logic tha
- **Unique advantages over NOSTROMO:** Native iOS (App Store) and Android companion apps with push notifications and a Chat UI, able to steer agents on local desktops and headless remote servers from; Windows support (ConPTY, WSL) in addition to macOS and Linux.; Git-worktree-per-agent isolation with in-app diff review, line-level annotations sent back to the agent, and GitHub/Linear task→worktree flows.; 30+ agent integrations with managed hook installers (Claude, Codex, Copilot, Cursor, Gemini, Grok, Droid, Amp, OpenCode, Pi…) rather than Claude-Code-only.; Durable, DB-backed orchestration primitives: Runs, Tasks, Dispatches with provenance, capability tokens, circuit breaker, nested-depth limits, and (pending) del

#### no_human (no-human-ai/no_human)

- **URL:** https://github.com/no-human-ai/no_human
- **Licence:** MIT (LICENSE: "Copyright (c) 2026 Eyal Golan") plus a TRADEMARK.md that forbids naming forks "no_human"/"no_human Pro", using the logo/wordmark, or running a hosted service under the name without perm
- **Status / last activity:** active — 2026-09-04 — /commits/main header reads "Commits on Sep 4, 2026" (10+ commits that day, incl. merge of PR #85 and "Visible worker-death instrumentation"); latest release v0.1.9 "The evidence release" 
- **Popularity:** 257 stars, 10 forks, 8 open / 2 closed issues, 6 open PRs on 2026-09-04; two visible committers (eyalgolan, Sreekant13); GitHub topics agent, agentic-ai, claude-code, coding-agent, mcp, multi-agent, o
- **Supervisor:** ai+rules
- **Drives Claude Code:** Yes, as the engine: the default coder backend runs Claude Code headless via the Claude Agent SDK (`query()` over the SDK-bundled CLI or `llm.local_cli_path`) with `permission_mode=bypassPermissions`, `max_turns`, hooks, `resume`, `effort`, `thinking`; reviewer/planner/supervisor/utility roles are pinned Claude models (`llm.review_model` claude-opus-4-8 etc.). Separately it ships a Claude Code plug
- **BYO subscription:** Yes — default `llm.auth_mode: subscription` using `CLAUDE_CODE_OAUTH_TOKEN` in `.no_human/.env`; docs/security.md "Single Billing Path": "Every auth variable that could redirect billing elsewhere is scrubbed from the process environment", and in subscription mode a present `ANTHROPIC_API_KEY` aborts
- **What it is:** "From ticket to reviewed pull request. Free and open-source, on your machine." A Python 3.12 daemon (`nh start` = web board + worker on 127.0.0.1:8420; also `nh serve --max-workers`, an Electron desktop app for macOS/Windows/Linux, and an MCP server `nh mcp-serve` usable from Claude Code/Cursor) that polls Jira/Linear/monday or imports GitHub/GitLab issues, plans, runs a coder session in a per-task git worktree, applies mechanical gates (tamper guard on test/assert counts, reproduction gate "tests must fail at the merge base and pass on the new tree", held-out tests), then an adversarial fresh-context reviewer of a different model "told to refute 'done'", opens a PR, and halts at `awaiting_a
- **Mechanism:** Headless SDK driving, no pty. `src/no_human/agent/claude_backend.py` docstring: "a thin wrapper over the Claude Agent SDK"; imports `claude_agent_sdk.query`, `ClaudeAgentOptions`, `HookMatcher`, `ToolUseBlock`, `ResultMessage`; passes `model`, `cwd`, `max_turns`, `max_buffer_size` (32 MiB), `permission_mode` (default "bypassPermissions"), `effort`, `resume`, `hooks`, `skills`, `thinking`, `setting_sources`, `env` (compaction window, scrubbed secrets), `cli_path`; consumes the async message stream and "keeps the LAST result event". It "does not read terminal screens or inject keystrokes". Control layer: `core/orchestrator.py` + `core/scheduler.py` give each task a fresh Orchestrator/backend and worktree; `core/bounds.py` ("hard, enforced limits — not advisory") holds StuckDetector (same error signature x2 advisory; same tool+input x3 advisory / x9 hard abort; edit x5 / x15; A-B-A-B ping-p
- **Performance evidence:** Self-published only. docs/NORTH_STAR_BENCH.md (run 2026-07-21, label expanded-core-v13): "25/53 ran (47%)" satisfied the goal unattended — 15 delivered changes + 10 correctly escalated, 3 skipped as non-runnable; "Median COST ratio (price-weighted, cache-aware): 0.1065" vs the original human sessions across 12 specs (1,562,314 vs 7,754,328 non-cache tokens); "Honest-escalation rate on gated tasks:
- **Maturity / risk:** Early (v0.1.x) but very active: first public release v0.1.0 on 2026-08-16, v0.1.9 on 2026-09-01, commits daily through 2026-09-04 (repo shows 257 stars, 10 forks, 8 open / 2 closed issues, 6 open PRs). Effectively a solo-author project (Eyal Golan) with one recurring outside contributor (Sreekant13) — bus factor ~1 and heavy API churn (backend abstraction only added 2026-08-01; issue #16 to port the MCP bridge to SDK 2.x). Self-reported open weaknesses in docs/ARCH_REVIEW.md: supervisor "fails o
- **Gap to NOSTROMO:** pty broker: spawn interactive `claude` in a pty, stream bytes/screen to a controller, inject text + C-c/esc/enter (D1) — nothing in no_human touches a terminal; interactive-TUI hang taxonomy and never-let-a-worker-idle loop: idle prompt / buffered text / permission prompt / context-full -> /compact / rate-limit stall / ; server-side injection guards (controller-role refusal, paused, user-active 60 s window, ready gate) and live human hand-off into a running worker (D9); cross-clone coordination: file-collision detection across clones sharing a remote, git-push 'pull now' broadcast, queued/acked push bus (D5); two-way Slack (mirror/ask/plan), remote viewer, fleet console, inter-instance bus (D10) — only one-way Slack/Teams webhooks exist; quota governance: per-account 5h/weekly utilisation + reset countdown and multi-account credential failover (D8) — its single-billing-path design actively scrub
- **Effort to close gap (agent estimate):** Roughly 14–18 engineer-weeks, i.e. rebuilding Nostromo's core rather than extending no_human, because the architectures are orthogonal (headless SDK task factory vs pty-level supervisor of interactive sessions). Breakdown: pty broker + screen serializer + guarded keystroke/control injection with controller/paused/user-active/ready guards ≈ 3–4 wks; interactive hang taxonomy + never-idle tick loop 
- **Unique advantages over NOSTROMO:** Adversarial fresh-context reviewer: 'A different model, in a session that never saw the coder's transcript, told to refute done', producing a file:line pass/fai; Mechanical tamper guard (net drop in test/assertion count, new skip/xfail markers, tautological assertions) and a reproduction gate (bugfix test must fail at th; Ticket-tracker intake (Jira Cloud, Linear, monday.com, GitHub/GitLab issues) and CI polling/trigger (GitLab CI, GitHub Actions, CircleCI, Jenkins) — a true tick; Eight-category blocker taxonomy with mandatory six-part escalation report and a WakeWatcher (after:2h / quota_refreshed / ci_green_on / pr_merged) that auto-res; Cost-weighted token budgets with cache-aware pricing, per-task spend caps, usage ledger, and a published cost analysis + North-Star benchmark harness (golden se

#### cc-switch (CC Switch) — with brief notes on sub2api and CLIProxyAPI

- **URL:** https://github.com/farion1231/cc-switch
- **Licence:** MIT (LICENSE: "MIT License / Copyright (c) 2025 Jason Young"). sub2api: LGPL-3.0. CLIProxyAPI: MIT.
- **Status / last activity:** active — Commits on main dated "Sep 4, 2026" (three fix(codex) commits) per github.com/farion1231/cc-switch/commits/main; latest release v3.20.1 published Aug 28, 2026 (v3.20.0 Aug 18, v3.19.2 Aug 6, v3.19.1 J
- **Popularity:** cc-switch: 131.1k stars, 9.0k forks (GitHub page, 2026-09-04); issue/PR numbering past #7000. sub2api: 40.4k stars. CLIProxyAPI: 50.4k stars, ~3,633 commits. No download or active-user figures publish
- **Supervisor:** none
- **Drives Claude Code:** Yes — purpose-built for it. Edits ~/.claude/settings.json (env ANTHROPIC_API_KEY / ANTHROPIC_BASE_URL; Claude Code hot-reloads, no restart), optional loopback proxy takeover at http://127.0.0.1:15721 that a running session picks up live, MCP/prompts/skills written into Claude's config with bidirectional sync, historical session browser with a Resume button (macOS opens a terminal in the project di
- **BYO subscription:** Fully BYO and free (MIT, no hosted tier): you supply your own API keys for third-party relays/aggregators/official API and/or your own Claude subscription login (handled by Claude Code's own OAuth flow, not stored or proxied by cc-switch). It does not pool, share or rotate Claude.ai subscription acc
- **What it is:** A cross-platform Tauri desktop app ("A cross-platform desktop All-in-One assistant for Claude Code, Codex, OpenCode, OpenClaw, Grok Build & Hermes Agent") that manages the CONFIGURATION of 8 AI coding tools (Claude Code, Claude Desktop, Codex, Gemini CLI, Grok Build, OpenCode, OpenClaw, Hermes Agent). Core: one-click switching between API PROVIDERS (50+ relay/aggregator presets, official API keys, custom endpoints) per tool, plus an optional local HTTP proxy (127.0.0.1:15721) with per-app "takeover", Anthropic-Messages<->OpenAI Chat/Responses format conversion, an auto-failover queue with circuit breaker and provider health badges, request logging + token/cost dashboard, a unified MCP / prom
- **Mechanism:** TWO DISTINCT THINGS, only one of which cc-switch does for Claude: (A) API-key PROVIDER switching — shipped. For Claude Code it writes env.ANTHROPIC_API_KEY + env.ANTHROPIC_BASE_URL into ~/.claude/settings.json ("Takes effect immediately after switching, no restart needed" — Claude Code hot-reloads settings.json; Codex needs a terminal restart; Gemini re-reads .env per request). With proxy takeover on, it rewrites ANTHROPIC_BASE_URL -> http://127.0.0.1:15721 and the proxy forwards each request to the currently-active provider, so a provider change applies to a LIVE Claude Code session with no restart ("the routing service immediately applies the change without requiring Claude Code session restarts"); disabling the proxy restores the original config. Failover (Settings > Advanced > Failover; prerequisites: proxy started + app takeover enabled + queue configured + auto-failover on) walks a
- **Performance evidence:** None published. No throughput, latency benchmarks, fleet sizes, user counts or case studies in README, manual or release notes; the routing doc asserts "Routing adds minimal latency (typically < 10ms)" without measurement. Only community-scale proxies: 131.1k stars / 9.0k forks shown on the repo page on 2026-09-04 (the reported ~131k is accurate), a documented weekly-ish release cadence (v3.13.0 A
- **Maturity / risk:** MATURITY: Actively maintained (commits Sep 4 2026; v3.20.1 Aug 28 2026), MIT, primary author Jason Young (farion1231) with community PRs; EN+ZH manual; signed macOS/Windows builds; SQLite SSOT with atomic writes and rotated backups. Known defects: #1394 (Mar 10 2026, closed) failover toggle could be persisted with takeover off; #4850 (Jul 1 2026, OPEN) multiple 'Claude Official' cards do not actually switch accounts (oauthAccount in ~/.claude.json not replaced); owner's own review of PR #3192 no
- **Gap to NOSTROMO:** Everything session-facing: a pty broker that owns each Claude Code process, ring-buffers bytes, serialises the screen and injects text/control keys (D1) — cc-sw; A headless stream-json worker driver with a turn-state machine (D2).; The supervisor loop itself: 10-min tick, hang taxonomy (idle / busy-stuck / permission prompt / drifting / context-full / rate-limit stall / usage cap), never-i; Doctrine encoding (attack-large-work, no-shortcuts, two-strike reframe, pick-recommended) and picker adjudication (D4).; Cross-worker coordination: git-remote-aware collision detection, push->pull-now broadcast, queued/acked push bus (D5).; Plan-driven operation: MASTER_PLAN as definition of work, ORCHESTRATOR_STATUS fleet memory, per-tick JSONL decision log, stop-when-complete (D6).
- **Effort to close gap (agent estimate):** Roughly 25-35 engineer-weeks — i.e. cc-switch is orthogonal and you would be building Nostromo beside it, not extending it. Breakdown: pty broker + screen serialiser + injection guards + MCP surface (D1/D9) ~6-8 wks; headless stream-json driver (D2) ~2; supervisor tick loop with hang taxonomy, doctrine rules and fixture-based categorisation tests (D3/D4) ~6-10 (the tuning against real screens domi
- **Unique advantages over NOSTROMO:** HTTP-level provider failover with a documented circuit breaker (per-app defaults, error-rate + consecutive-failure triggers, half-open probing, health badges, f; Protocol conversion (Anthropic Messages <-> OpenAI Chat Completions / Responses, streaming both ways) so Claude Code can run against any OpenAI-compatible or 50; Live, restart-free provider hot-switching for Claude Code via settings.json hot-reload and proxy takeover.; Breadth: manages 8 tools (Claude Code, Claude Desktop, Codex, Gemini CLI, Grok Build, OpenCode, OpenClaw, Hermes) with a unified MCP/prompts/skills panel and bi; Token/cost dashboard with models.dev auto-pricing, per-model pricing overrides, proxy-log + CLI-session-log dual sourcing, and a cross-tool historical session b

## Appendix E — Completeness critic report (Workflow 2, verbatim)

### Completeness critique — NOSTROMO comparison (as of 2026-09-04)

**Method caveat.** This session's WebSearch budget was already exhausted (200/200), and DuckDuckGo/Bing/Brave/Google, `support.claude.com` and `agentclientprotocol.com` are egress-blocked; GitHub `/search` returned 429. Evidence below comes from GitHub topic pages (`claude-code`, `agent-orchestration`, `coding-agents`, `tmux`, `ai-coding-agents`, `multi-agent`, sorted by stars and by recency, pages 1–2), direct repo/README/commit-page fetches, the Claude Code CHANGELOG and `code.claude.com` legal page. Dates were taken from "Commits on … 2026" headers or topic-page "Updated" stamps, not the summariser's guesses (it mis-dated cc-switch as 2024 and Orca as 2025).

#### (1) Significant projects missing from BOTH lists

**Supervisor-class omission (should be deep-read):**
- **agent-deck** — https://github.com/asheshgoplani/agent-deck — Go, MIT, 837★, last commit 2026-08-24 (v1.15.0). tmux-based, status detection (running/waiting/idle/error), **LLM "conductor" sessions that "watch for sessions that need help, auto-respond when confident, and escalate to you when they can't"**, a notify-daemon that "sends parent nudges when child sessions move running -> waiting|error|idle", and a **watchdog that injects a `report status?` nudge after 10 min of unchanged pane hash in `waiting`**, auto-restarts critical sessions with rate limits, Telegram/Slack bridge, per-profile Claude `config_dir` accounts + `session switch-account`, cost hard-stops, token-guarded HTTP API (https://raw.githubusercontent.com/asheshgoplani/agent-deck/main/documentation/WATCHDOG.md). This overlaps NOSTROMO D1/D3/D4/D8/D9/D10 more than any deep-read candidate except Gas Town.

**Large human-driven multiplexers absent even from the surveyed list:**
- **Orca** — https://github.com/stablyai/orca — 61.6★k, MIT, active 2026-09-04; "ADE for a fleet of parallel agents", pty terminals + CLI, "run any coding agent with your own subscription". Largest project in the category; its absence is conspicuous.
- **cmux** — https://github.com/manaflow-ai/cmux — 26.8k★, GPL-3, Ghostty terminal with agent-attention notifications.
- **Superset** — https://github.com/superset-sh/superset — 13.7k★, Elastic-2.0, active 2026-09-04.
- **omnigent** — https://github.com/omnigent-ai/omnigent — 9.7k★, Apache-2.0, active 2026-09-04; claude-sdk harness *and* tmux/bwrap pty wrapper, 3-level policies, "Polly" delegating orchestrator.
- **Emdash** — https://github.com/generalaction/emdash — 5.6k★, Apache-2.0, active.
- **Agent of Empires** — https://github.com/njbrake/agent-of-empires — Rust, MIT, 3.2k★, active 2026-09-04; tmux, status detection, web/phone dashboard, HTTP API, ACP path.
- **coder/xum** (ex-mux) — https://github.com/coder/xum — 2k★, AGPL.
- **Gas City** — https://github.com/gastownhall/gascity — 1.2k★, MIT, active 2026-09-04; Gas Town's extracted successor with a "controller/supervisor loop that reconciles desired state" + health patrol.
- **kandev** — https://github.com/kdlbs/kandev — 748★, AGPL, drives 22 agents via **ACP**; **ai-maestro** — https://github.com/23blocks-OS/ai-maestro — 761★; **no_human** — https://github.com/no-human-ai/no_human — 257★, Symphony-like ticket→PR with hang detection; **Rove** (116★, owns PTYs) and **Coven** (Rust pty daemon, 46★).

**Quota/account-adjacent omissions (D8):** **cc-switch** https://github.com/farion1231/cc-switch (131k★, local proxy with auto-failover/circuit-breaker), **sub2api** https://github.com/Wei-Shaw/sub2api (40k★, pools subscription accounts as an API, self-warns it "may violate the terms of service of Anthropic"), **CLIProxyAPI** (50k★). The claude-swap/teamclaude/Claudexor cluster under-represents this space by two orders of magnitude.

#### (2) Structural trends the comparison must state

1. **ACP is becoming the structured control channel.** `claude-agent-acp` (https://github.com/zed-industries/claude-agent-acp, agentclientprotocol org, Apache-2.0, 2.5k★) wraps the **Claude Agent SDK, not the TUI**, exposing prompts, tool calls with permission requests, terminals and TODO lists; kandev, AoE and omnigent already consume it. Note the limit: ACP gives status/permission events without pty scraping, but not NOSTROMO's D1 ownership of the interactive TUI.
2. **Anthropic is absorbing pieces of D3/D5/D8.** CHANGELOG (https://raw.githubusercontent.com/anthropics/claude-code/main/CHANGELOG.md): 2.1.234/2.1.248 "continues your session automatically when a claude.ai usage limit resets"; 2.1.250/2.1.251 cross-session `SendMessage`/`ListAgents` with `notify_when_idle`; 2.1.238 `self-hosted-runner`; 2.1.235 Remote Control offline detection.
3. **ToS pressure is now explicit, not inferred.** https://code.claude.com/docs/en/legal-and-compliance: OAuth is "intended exclusively for purchasers of … subscription plans … to support ordinary use"; "Advertised usage limits for Pro and Max plans assume ordinary, individual usage"; developers "may not collect, store, or intermediate Claude.ai credentials or session tokens"; "Anthropic reserves the right to take measures … without prior notice." NOSTROMO's credential hot-swap (D8) and 4–5 parallel Max sessions sit squarely in the grey zone; state it.
4. **The winning open-source shape is the human-driven multiplexer** (Orca, Superset, herdr, cmux, Emdash, AoE). Autonomous act-don't-ask supervision remains rare (agent-deck conductor/watchdog, Gas City patrol, no_human) — this validates NOSTROMO's differentiator but also shows agent-deck already ships a 10-minute waiting-nudge cadence.
5. **Licence drift and sunsetting:** AGPL→Apache (herdr, Paseo), Elastic/Commons-Clause/AGPL source-available forks, Vibe Kanban's deliberate sunset banner (2026-04-24), Gas Town→Gas City, Aperant 2.x in maintenance mode pending a 3.0 rebuild.

#### (3) Deep-read verdicts to caveat

- **Gas Town "dormant"** — last commit 2026-07-23 (https://github.com/steveyegge/gastown/commits/main), and the active successor Gas City carries the supervisor loop; recast as "superseded" and compare Gas City.
- **Aperant/Auto-Claude "dormant"** — 14.6k★, AGPL, explicitly maintenance-mode with 3.0 in a separate repo (https://github.com/AndyMik90/Aperant); "in transition", not dormant.
- **Vibe Kanban "dead"** — deliberately sunset 2026-04-24 ("Add README sunsetting banner"), repo not archived (https://github.com/BloopAI/vibe-kanban/commits/main).
- **Agent Farm "dormant"** — last code commit 2026-03-26 but docs touched 2026-09-01; low-activity rather than abandoned.
- **AO "no idle-timeout/auto-continue"** (verifier medium) — README confirms: only a "Needs you" Kanban column, no nudge logic; upgrade confidence, but note it is very active (2026-09-04).
- **claude-swap cluster** — mis-scoped without cc-switch/sub2api (above).
- **Orca/Kimaki-style "use your own subscription" framing** should be cross-referenced to the legal text in §2.3 rather than treated as neutral.

## Appendix F — Sources cited by the deep-reads (990 URLs)

Survey-lane candidates' primary URLs are in Appendix C.

- https://amux.io/faq/ , https://amux.io/pricing/ , https://amux.io/guides/running-10-plus-agents/ , https://amux.io/blog/parallel-agents-isolated-worktrees/ (all egress-blocked; search snippets only)
- https://aoagents.dev/docs (egress-blocked; not read directly)
- https://api.github.com/repos/Untrivial-ai/agent-orchestrator (HTTP 403 via proxy; counts taken from the repo page instead)
- https://api.github.com/repos/asheshgoplani/agent-deck (HTTP 403 via proxy)
- https://api.github.com/repos/herdrdev/herdr (HTTP 403 from proxy; repo page metrics used instead)
- https://api.github.com/repos/manaflow-ai/cmux
- https://api.github.com/repos/mixpeek/amux (403 from this environment; star/fork counts taken from the repo page instead)
- https://api.github.com/repos/stablyai/orca
- https://apps.apple.com/us/app/amux-agent-multiplexer/id6760410435 (egress-blocked; linked from README)
- https://apps.apple.com/us/app/paseo-claude-code-codex/id6758887924 (search snippet: not enough ratings)
- https://aws.amazon.com/blogs/opensource/introducing-cli-agent-orchestrator-transforming-developer-cli-tools-into-a-multi-agent-powerhouse/ (announcement 2025-10-22; page egress-blocked, date/claims taken from search snippets)
- https://claudeers.com/claude-swap (egress-blocked; likely origin of the third-party 'not an Anthropic product' wording)
- https://code.claude.com/docs/en/agent-sdk/hosting
- https://code.claude.com/docs/en/agent-sdk/overview
- https://code.claude.com/docs/en/agent-sdk/quickstart
- https://code.claude.com/docs/en/agent-sdk/secure-deployment
- https://code.claude.com/docs/en/agent-teams
- https://code.claude.com/docs/en/agent-view
- https://code.claude.com/docs/en/agents
- https://code.claude.com/docs/en/authentication
- https://code.claude.com/docs/en/channels
- https://code.claude.com/docs/en/channels-reference
- https://code.claude.com/docs/en/cli-reference
- https://code.claude.com/docs/en/costs
- https://code.claude.com/docs/en/cross-session-messaging
- https://code.claude.com/docs/en/data-usage
- https://code.claude.com/docs/en/errors
- https://code.claude.com/docs/en/goal
- https://code.claude.com/docs/en/headless
- https://code.claude.com/docs/en/hooks
- https://code.claude.com/docs/en/interactive-mode
- https://code.claude.com/docs/en/interactive-mode (Wait for a usage limit to reset)
- https://code.claude.com/docs/en/legal-and-compliance
- https://code.claude.com/docs/en/model-config
- https://code.claude.com/docs/en/remote-control
- https://code.claude.com/docs/en/scheduled-tasks
- https://code.claude.com/docs/en/sessions
- https://code.claude.com/docs/en/settings-reference (autoContinueAtUsageLimit, crossSessionInbound, dialogExpiry, disableAgentView, promptSuggestionEnabled)
- https://code.claude.com/docs/en/slack
- https://code.claude.com/docs/en/statusline
- https://code.claude.com/docs/en/workflows
- https://code.claude.com/docs/llms.txt
- https://composio.dev/blog/the-self-improving-ai-system-that-built-itself (egress-blocked)
- https://dashen-tech.com/en/dev-tools/agent-deck-ai-session-manager/ (egress-blocked)
- https://dev.to/arshtechpro/multica-an-open-source-platform-for-managing-ai-coding-agents-like-teammates-2469 (egress-blocked; snippet only)
- https://dev.to/asheshgoplani/how-to-manage-multiple-claude-code-gemini-and-codex-sessions-in-one-terminal-1dci (egress-blocked)
- https://enterprisedna.co/resources/ai-pulse/ai-pulse-2026-07-31-multi-account-claude-code-switchers-are-having-a-convergent/ (egress-blocked; search snippet only)
- https://gist.github.com/johnlindquist/4174127de90e1734d58fce64c6b52b62 and https://gist.github.com/thanakijwanavit/92088edfdd097397dc2c9ef9e8448f5f (community write-ups)
- https://gist.github.com/yurukusa/d880ecc984af5d664f003daf85f956e3
- https://github.com/24601/gastown-patrol (third-party stall-patrol scripts, archived Feb 2026)
- https://github.com/AliHamzaAzam/repomon
- https://github.com/AliHamzaAzam/repomon/blob/main/LICENSE
- https://github.com/AliHamzaAzam/repomon/blob/main/STATUS.md
- https://github.com/AliHamzaAzam/repomon/blob/main/crates/repomon-daemon/src/auto_continue.rs
- https://github.com/AliHamzaAzam/repomon/blob/main/crates/repomon-daemon/src/remote.rs
- https://github.com/AliHamzaAzam/repomon/blob/main/crates/repomon-daemon/src/rpc.rs
- https://github.com/AliHamzaAzam/repomon/blob/main/crates/repomon-daemon/src/standing.rs
- https://github.com/AliHamzaAzam/repomon/blob/main/crates/repomon-daemon/src/usage_watch.rs
- https://github.com/AliHamzaAzam/repomon/blob/main/crates/repomon-mcp/assets/repomind.md
- https://github.com/AliHamzaAzam/repomon/blob/main/crates/repomon-mcp/src/lib.rs
- https://github.com/AliHamzaAzam/repomon/blob/main/docs/agent-supervision.md
- https://github.com/AliHamzaAzam/repomon/blob/main/docs/agents.md
- https://github.com/AliHamzaAzam/repomon/blob/main/docs/architecture.md
- https://github.com/AliHamzaAzam/repomon/blob/main/docs/cross-kind-orchestration-limitation.md
- https://github.com/AliHamzaAzam/repomon/blob/main/docs/desktop.md
- https://github.com/AliHamzaAzam/repomon/blob/main/docs/messaging.md
- https://github.com/AliHamzaAzam/repomon/blob/main/docs/protocol.md
- https://github.com/AliHamzaAzam/repomon/commits/main
- https://github.com/AliHamzaAzam/repomon/issues?q=is%3Aissue
- https://github.com/AliHamzaAzam/repomon/releases
- https://github.com/AliHamzaAzam/repomon/tree/main/.github/workflows
- https://github.com/ComposioHQ/agent-orchestrator/discussions/526 (competitive comparison; partly stale: 'Linear-only', 'no UI')
- https://github.com/Dicklesworthstone/Dicklesworthstone
- https://github.com/Dicklesworthstone/claude_code_agent_farm
- https://github.com/Dicklesworthstone/claude_code_agent_farm/blob/main/CHANGELOG.md
- https://github.com/Dicklesworthstone/claude_code_agent_farm/blob/main/LICENSE
- https://github.com/Dicklesworthstone/claude_code_agent_farm/blob/main/prompts/cooperating_agents_improvement_prompt_for_python_fastapi_postgres.txt
- https://github.com/Dicklesworthstone/claude_code_agent_farm/commits/main
- https://github.com/Dicklesworthstone/claude_code_agent_farm/issues/1
- https://github.com/Dicklesworthstone/claude_code_agent_farm/issues/2
- https://github.com/Dicklesworthstone/claude_code_agent_farm/issues/4
- https://github.com/Dicklesworthstone/claude_code_agent_farm/issues/5
- https://github.com/Dicklesworthstone/claude_code_agent_farm/issues?q=is%3Aissue
- https://github.com/Dicklesworthstone/claude_code_agent_farm/releases
- https://github.com/Dicklesworthstone/claude_code_agent_farm/tree/main/prompts
- https://github.com/Dicklesworthstone/ntm
- https://github.com/Dicklesworthstone/ntm/blob/main/SKILL.md
- https://github.com/Dicklesworthstone/ntm/blob/main/docs/robot-attention-state.md
- https://github.com/Dicklesworthstone/ntm/commits/main
- https://github.com/Dicklesworthstone/ntm/releases
- https://github.com/Dicklesworthstone/ntm/tree/main/docs
- https://github.com/EricBois/herdr-nudge
- https://github.com/KarpelesLab/teamclaude
- https://github.com/KarpelesLab/teamclaude/blob/master/LICENSE
- https://github.com/KarpelesLab/teamclaude/blob/master/docs/compliance.md
- https://github.com/KarpelesLab/teamclaude/commits/master
- https://github.com/Siigari/claude-heartbeat
- https://github.com/Talador12/agent-of-agent-of-empires
- https://github.com/Untrivial-ai/agent-orchestrator
- https://github.com/Untrivial-ai/agent-orchestrator/blob/main/AGENTS.md
- https://github.com/Untrivial-ai/agent-orchestrator/blob/main/CLAUDE.md
- https://github.com/Untrivial-ai/agent-orchestrator/blob/main/LICENSE
- https://github.com/Untrivial-ai/agent-orchestrator/blob/main/docs/STATUS.md
- https://github.com/Untrivial-ai/agent-orchestrator/blob/main/docs/adr/0001-lan-listener-for-mobile.md
- https://github.com/Untrivial-ai/agent-orchestrator/blob/main/docs/adr/0004-cloudflare-tunnel-for-remote-mobile-access.md
- https://github.com/Untrivial-ai/agent-orchestrator/blob/main/docs/ao-start-bootstrapper-and-npm-deprecation.md
- https://github.com/Untrivial-ai/agent-orchestrator/blob/main/docs/architecture.md
- https://github.com/Untrivial-ai/agent-orchestrator/blob/main/docs/backend-code-structure.md
- https://github.com/Untrivial-ai/agent-orchestrator/blob/main/docs/cli/README.md
- https://github.com/Untrivial-ai/agent-orchestrator/blob/main/docs/cloud-development.md
- https://github.com/Untrivial-ai/agent-orchestrator/blob/main/docs/daemon-environment.md
- https://github.com/Untrivial-ai/agent-orchestrator/blob/main/docs/development.md
- https://github.com/Untrivial-ai/agent-orchestrator/blob/main/docs/plans/session-lifecycle-persistence.md
- https://github.com/Untrivial-ai/agent-orchestrator/blob/main/docs/scm-observer.md
- https://github.com/Untrivial-ai/agent-orchestrator/blob/main/docs/telemetry.md
- https://github.com/Untrivial-ai/agent-orchestrator/commits/main
- https://github.com/Untrivial-ai/agent-orchestrator/discussions/526
- https://github.com/Untrivial-ai/agent-orchestrator/issues
- https://github.com/Untrivial-ai/agent-orchestrator/issues/4776
- https://github.com/Untrivial-ai/agent-orchestrator/issues/4810
- https://github.com/Untrivial-ai/agent-orchestrator/issues/4871
- https://github.com/Untrivial-ai/agent-orchestrator/issues/4881
- https://github.com/Untrivial-ai/agent-orchestrator/issues/4884
- https://github.com/Untrivial-ai/agent-orchestrator/issues/4888
- https://github.com/Untrivial-ai/agent-orchestrator/issues/4890
- https://github.com/Untrivial-ai/agent-orchestrator/issues/4898
- https://github.com/Untrivial-ai/agent-orchestrator/issues?q=is%3Aissue+slack+OR+notifier+OR+telegram+OR+discord+OR+%22usage+limit%22+OR+%22rate+limit%22
- https://github.com/Untrivial-ai/agent-orchestrator/issues?q=is%3Aissue+stuck+OR+hung+OR+idle+OR+stall
- https://github.com/Untrivial-ai/agent-orchestrator/pulls?q=is%3Apr+claude+account
- https://github.com/Untrivial-ai/agent-orchestrator/pulls?q=is%3Apr+usage+window+OR+boost+OR+%22oauth+usage%22+OR+%22rate+limit%22
- https://github.com/Untrivial-ai/agent-orchestrator/releases
- https://github.com/Untrivial-ai/agent-orchestrator/releases/tag/metrics-v1
- https://github.com/Untrivial-ai/agent-orchestrator/tree/main/backend/internal
- https://github.com/Untrivial-ai/agent-orchestrator/tree/main/backend/internal/adapters/agent
- https://github.com/Untrivial-ai/agent-orchestrator/tree/main/backend/internal/domain
- https://github.com/Untrivial-ai/agent-orchestrator/tree/main/backend/internal/httpd/controllers
- https://github.com/Untrivial-ai/agent-orchestrator/tree/main/packages
- https://github.com/Wei-Shaw/sub2api
- https://github.com/Wei-Shaw/sub2api/commits/main
- https://github.com/Wei-Shaw/sub2api/releases
- https://github.com/Yeachan-Heo/oh-my-claudecode
- https://github.com/Yeachan-Heo/oh-my-claudecode/blob/main/LICENSE
- https://github.com/Yeachan-Heo/oh-my-claudecode/blob/main/SECURITY.md
- https://github.com/Yeachan-Heo/oh-my-claudecode/blob/main/docs/ARCHITECTURE.md
- https://github.com/Yeachan-Heo/oh-my-claudecode/blob/main/docs/COMPATIBILITY.md
- https://github.com/Yeachan-Heo/oh-my-claudecode/blob/main/docs/DELEGATION-ENFORCER.md
- https://github.com/Yeachan-Heo/oh-my-claudecode/blob/main/docs/FEATURES.md
- https://github.com/Yeachan-Heo/oh-my-claudecode/blob/main/docs/HOOKS.md
- https://github.com/Yeachan-Heo/oh-my-claudecode/blob/main/docs/MIGRATION.md
- https://github.com/Yeachan-Heo/oh-my-claudecode/blob/main/docs/OPENCLAW-ROUTING.md
- https://github.com/Yeachan-Heo/oh-my-claudecode/blob/main/docs/PERFORMANCE-MONITORING.md
- https://github.com/Yeachan-Heo/oh-my-claudecode/blob/main/docs/REFERENCE.md
- https://github.com/Yeachan-Heo/oh-my-claudecode/blob/main/docs/TEAM-WORKTREE-MODE.md
- https://github.com/Yeachan-Heo/oh-my-claudecode/blob/main/docs/geobench.md
- https://github.com/Yeachan-Heo/oh-my-claudecode/blob/main/skills/team/SKILL.md
- https://github.com/Yeachan-Heo/oh-my-claudecode/blob/main/src/cli/team.ts
- https://github.com/Yeachan-Heo/oh-my-claudecode/blob/main/src/features/rate-limit-wait/daemon.ts
- https://github.com/Yeachan-Heo/oh-my-claudecode/blob/main/src/hooks/ralph/loop.ts
- https://github.com/Yeachan-Heo/oh-my-claudecode/blob/main/src/hooks/ralph/verifier.ts
- https://github.com/Yeachan-Heo/oh-my-claudecode/blob/main/src/hooks/team-leader-nudge-hook.ts
- https://github.com/Yeachan-Heo/oh-my-claudecode/blob/main/src/mcp/team-server.ts
- https://github.com/Yeachan-Heo/oh-my-claudecode/blob/main/src/team/cli-worker-contract.ts
- https://github.com/Yeachan-Heo/oh-my-claudecode/blob/main/src/team/heartbeat.ts
- https://github.com/Yeachan-Heo/oh-my-claudecode/blob/main/src/team/idle-nudge.ts
- https://github.com/Yeachan-Heo/oh-my-claudecode/blob/main/src/team/leader-nudge-guidance.ts
- https://github.com/Yeachan-Heo/oh-my-claudecode/blob/main/src/team/merge-orchestrator.ts
- https://github.com/Yeachan-Heo/oh-my-claudecode/blob/main/src/team/monitor.ts
- https://github.com/Yeachan-Heo/oh-my-claudecode/blob/main/src/team/pane-readiness.ts
- https://github.com/Yeachan-Heo/oh-my-claudecode/blob/main/src/team/permissions.ts
- https://github.com/Yeachan-Heo/oh-my-claudecode/blob/main/src/team/recovery-saga.ts
- https://github.com/Yeachan-Heo/oh-my-claudecode/blob/main/src/team/runtime.ts
- https://github.com/Yeachan-Heo/oh-my-claudecode/blob/main/src/team/tmux-comm.ts
- https://github.com/Yeachan-Heo/oh-my-claudecode/blob/main/src/team/usage-tracker.ts
- https://github.com/Yeachan-Heo/oh-my-claudecode/blob/main/src/team/worker-bootstrap.ts
- https://github.com/Yeachan-Heo/oh-my-claudecode/blob/main/src/team/worker-health.ts
- https://github.com/Yeachan-Heo/oh-my-claudecode/blob/main/src/team/worker-launch-ack.ts
- https://github.com/Yeachan-Heo/oh-my-claudecode/blob/main/src/team/worker-restart.ts
- https://github.com/Yeachan-Heo/oh-my-claudecode/commits/main
- https://github.com/Yeachan-Heo/oh-my-claudecode/issues/3849
- https://github.com/Yeachan-Heo/oh-my-claudecode/issues/3920
- https://github.com/Yeachan-Heo/oh-my-claudecode/issues?q=is%3Aissue+hook+timeout+OR+slow+OR+latency+OR+overhead
- https://github.com/Yeachan-Heo/oh-my-claudecode/issues?q=is%3Aissue+sort%3Aupdated-desc
- https://github.com/Yeachan-Heo/oh-my-claudecode/issues?q=is%3Aissue+worker+stuck+OR+idle+OR+hang
- https://github.com/Yeachan-Heo/oh-my-claudecode/releases
- https://github.com/Yeachan-Heo/oh-my-claudecode/tree/main/src/team
- https://github.com/Yeachan-Heo/oh-my-codex/blob/main/skills/team/SKILL.md
- https://github.com/agencyenterprise/paperclip-ai
- https://github.com/andyrewlee/awesome-agent-orchestrators
- https://github.com/anthropics/claude-agent-sdk-python
- https://github.com/anthropics/claude-code
- https://github.com/anthropics/claude-code (README; 144.1k stars, 23.0k forks)
- https://github.com/anthropics/claude-code/blob/main/LICENSE.md
- https://github.com/anthropics/claude-code/commits/main
- https://github.com/anthropics/claude-code/commits/main (latest: Sep 3, 2026)
- https://github.com/anthropics/claude-code/issues/12021
- https://github.com/anthropics/claude-code/issues/17118
- https://github.com/anthropics/claude-code/issues/24690
- https://github.com/anthropics/claude-code/issues/31021 (via search snippet)
- https://github.com/anthropics/claude-code/issues/35856
- https://github.com/anthropics/claude-code/issues/37686
- https://github.com/anthropics/claude-code/issues/40515
- https://github.com/anthropics/claude-code/issues/43556
- https://github.com/anthropics/claude-code/issues/45016
- https://github.com/anthropics/claude-code/issues/56250
- https://github.com/anthropics/claude-code/issues/62426
- https://github.com/anthropics/claude-code/issues/65216
- https://github.com/anthropics/claude-code/issues/68501
- https://github.com/anthropics/claude-code/issues/72171
- https://github.com/anthropics/claude-code/issues/72221
- https://github.com/anthropics/claude-code/issues/73332
- https://github.com/anthropics/claude-code/issues/75037
- https://github.com/anthropics/claude-code/issues/76727
- https://github.com/anthropics/claude-code/issues/82266
- https://github.com/anthropics/claude-code/releases and https://github.com/anthropics/claude-code/releases/tag/v2.1.260
- https://github.com/asheshgoplani/agent-deck
- https://github.com/asheshgoplani/agent-deck/blob/main/conductor/HEARTBEAT_RULES.md
- https://github.com/asheshgoplani/agent-deck/commits/main
- https://github.com/asheshgoplani/agent-deck/issues
- https://github.com/asheshgoplani/agent-deck/issues/1186
- https://github.com/asheshgoplani/agent-deck/issues/1358
- https://github.com/asheshgoplani/agent-deck/issues/1802
- https://github.com/asheshgoplani/agent-deck/issues/1817
- https://github.com/asheshgoplani/agent-deck/issues/1996
- https://github.com/asheshgoplani/agent-deck/issues/2077
- https://github.com/asheshgoplani/agent-deck/issues/2099
- https://github.com/asheshgoplani/agent-deck/issues/250
- https://github.com/asheshgoplani/agent-deck/issues/666
- https://github.com/asheshgoplani/agent-deck/issues?q=is%3Aissue+switch-account+OR+%22switch+account%22+OR+failover
- https://github.com/asheshgoplani/agent-deck/releases
- https://github.com/awslabs/cli-agent-orchestrator
- https://github.com/awslabs/cli-agent-orchestrator/blob/main/CODEBASE.md
- https://github.com/awslabs/cli-agent-orchestrator/blob/main/LICENSE
- https://github.com/awslabs/cli-agent-orchestrator/blob/main/docs/agent-profile.md
- https://github.com/awslabs/cli-agent-orchestrator/blob/main/docs/agui.md
- https://github.com/awslabs/cli-agent-orchestrator/blob/main/docs/api.md
- https://github.com/awslabs/cli-agent-orchestrator/blob/main/docs/claude-code.md
- https://github.com/awslabs/cli-agent-orchestrator/blob/main/docs/configuration.md
- https://github.com/awslabs/cli-agent-orchestrator/blob/main/docs/control-planes.md
- https://github.com/awslabs/cli-agent-orchestrator/blob/main/docs/event-driven-architecture.md
- https://github.com/awslabs/cli-agent-orchestrator/blob/main/docs/external-tool-integration.md
- https://github.com/awslabs/cli-agent-orchestrator/blob/main/docs/fleet-coordinator.md
- https://github.com/awslabs/cli-agent-orchestrator/blob/main/docs/flows.md
- https://github.com/awslabs/cli-agent-orchestrator/blob/main/docs/herdr.md
- https://github.com/awslabs/cli-agent-orchestrator/blob/main/docs/inbox-delivery.md
- https://github.com/awslabs/cli-agent-orchestrator/blob/main/docs/memory.md
- https://github.com/awslabs/cli-agent-orchestrator/blob/main/docs/otel-deployment.md
- https://github.com/awslabs/cli-agent-orchestrator/blob/main/docs/plugins.md
- https://github.com/awslabs/cli-agent-orchestrator/blob/main/docs/self-learning.md
- https://github.com/awslabs/cli-agent-orchestrator/blob/main/docs/terminal-lifecycle.md
- https://github.com/awslabs/cli-agent-orchestrator/blob/main/docs/tmux.md
- https://github.com/awslabs/cli-agent-orchestrator/blob/main/docs/tool-restrictions.md
- https://github.com/awslabs/cli-agent-orchestrator/blob/main/docs/web-ui.md
- https://github.com/awslabs/cli-agent-orchestrator/blob/main/docs/workflows.md
- https://github.com/awslabs/cli-agent-orchestrator/blob/main/docs/working-directory.md
- https://github.com/awslabs/cli-agent-orchestrator/blob/main/skills/cao-session-management/SKILL.md
- https://github.com/awslabs/cli-agent-orchestrator/blob/main/skills/cao-supervisor-protocols/SKILL.md
- https://github.com/awslabs/cli-agent-orchestrator/commits/main
- https://github.com/awslabs/cli-agent-orchestrator/commits/main/docs/herdr.md
- https://github.com/awslabs/cli-agent-orchestrator/issues/405
- https://github.com/awslabs/cli-agent-orchestrator/issues/538
- https://github.com/awslabs/cli-agent-orchestrator/issues/641
- https://github.com/awslabs/cli-agent-orchestrator/issues/659
- https://github.com/awslabs/cli-agent-orchestrator/issues/689
- https://github.com/awslabs/cli-agent-orchestrator/issues/708
- https://github.com/awslabs/cli-agent-orchestrator/issues/711
- https://github.com/awslabs/cli-agent-orchestrator/issues/728
- https://github.com/awslabs/cli-agent-orchestrator/issues?q=is%3Aissue
- https://github.com/awslabs/cli-agent-orchestrator/pull/693
- https://github.com/awslabs/cli-agent-orchestrator/pull/712
- https://github.com/awslabs/cli-agent-orchestrator/releases
- https://github.com/awslabs/cli-agent-orchestrator/releases/tag/v2.5.0
- https://github.com/bradAGI/awesome-cli-coding-agents
- https://github.com/bradagi/awesome-cli-coding-agents
- https://github.com/code-yeongyu/oh-my-openagent
- https://github.com/cowcow02/herdr-agent-orchestrator
- https://github.com/cryppadotta
- https://github.com/cskwork/oh-my-symphony (Apache-2.0, 24★; 8 agent CLIs incl. `claude -p --output-format stream-json --verbose`)
- https://github.com/douglascorrea/herdr-agent-inbox
- https://github.com/doxaras/claude-rotate (via search snippet)
- https://github.com/fairy-pitta/cc-account-switcher (via search snippet)
- https://github.com/farion1231/cc-switch
- https://github.com/farion1231/cc-switch/commits/main
- https://github.com/farion1231/cc-switch/issues/1394
- https://github.com/farion1231/cc-switch/issues/1928
- https://github.com/farion1231/cc-switch/issues/3941
- https://github.com/farion1231/cc-switch/issues/4850
- https://github.com/farion1231/cc-switch/issues/4913
- https://github.com/farion1231/cc-switch/issues/5231
- https://github.com/farion1231/cc-switch/pull/3192
- https://github.com/farion1231/cc-switch/pulls?q=is%3Apr+Claude+%E5%AE%98%E6%96%B9%E8%B4%A6%E5%8F%B7
- https://github.com/farion1231/cc-switch/releases
- https://github.com/farion1231/cc-switch/releases/tag/v3.14.0
- https://github.com/farion1231/cc-switch/releases/tag/v3.16.1
- https://github.com/farion1231/cc-switch/releases/tag/v3.16.2
- https://github.com/farion1231/cc-switch/releases/tag/v3.17.0
- https://github.com/farion1231/cc-switch/releases/tag/v3.18.0
- https://github.com/farion1231/cc-switch/releases/tag/v3.20.0
- https://github.com/farion1231/cc-switch/releases/tag/v3.20.1
- https://github.com/farion1231/cc-switch/releases?page=2
- https://github.com/gastownhall
- https://github.com/gastownhall (org page: gascity/beads/gascity-packs active Sep 4 2026)
- https://github.com/gastownhall/gascity
- https://github.com/gastownhall/gascity and https://github.com/gastownhall/gascity/blob/main/docs/getting-started/coming-from-gastown.md
- https://github.com/gastownhall/gascity-dashboard
- https://github.com/gastownhall/gascity-packs
- https://github.com/gastownhall/gascity/blob/main/LICENSE
- https://github.com/gastownhall/gascity/commits/main
- https://github.com/gastownhall/gascity/issues
- https://github.com/gastownhall/gascity/issues/1400
- https://github.com/gastownhall/gascity/issues/19
- https://github.com/gastownhall/gascity/issues/3279
- https://github.com/gastownhall/gascity/issues/4602
- https://github.com/gastownhall/gascity/issues/5185
- https://github.com/gastownhall/gascity/issues/5727
- https://github.com/gastownhall/gascity/issues/5877
- https://github.com/gastownhall/gascity/issues/5886
- https://github.com/gastownhall/gascity/issues/5954
- https://github.com/gastownhall/gascity/issues/5983
- https://github.com/gastownhall/gascity/pull/5924
- https://github.com/gastownhall/gascity/releases
- https://github.com/gastownhall/gascity/releases/tag/v1.4.0
- https://github.com/gastownhall/gascity/releases/tag/v1.4.1
- https://github.com/gastownhall/gastown
- https://github.com/gastownhall/gastown (repo page: stars/forks/licence/commit count; fetched 2026-09-04)
- https://github.com/gastownhall/gastown/blob/main/CHANGELOG.md (dated version history; quota_dog, PauseBackoff, escalation channels, nudge modes)
- https://github.com/gastownhall/gastown/blob/main/LICENSE (MIT, Copyright (c) 2025 Steve Yegge)
- https://github.com/gastownhall/gastown/blob/main/README.md
- https://github.com/gastownhall/gastown/blob/main/docs/HOOKS.md
- https://github.com/gastownhall/gastown/blob/main/docs/agent-provider-integration.md (send-keys/capture-pane, ready_prompt_prefix, non_interactive, hooks)
- https://github.com/gastownhall/gastown/blob/main/docs/design/architecture.md
- https://github.com/gastownhall/gastown/blob/main/docs/design/directives-and-overlays.md
- https://github.com/gastownhall/gastown/blob/main/docs/design/escalation.md (email/SMS/Slack one-way; gt escalate ack; 4 h stale re-escalation)
- https://github.com/gastownhall/gastown/blob/main/docs/design/model-aware-molecules.md
- https://github.com/gastownhall/gastown/blob/main/docs/design/polecat-lifecycle-patrol.md (30-min/60-s thresholds, restart-first)
- https://github.com/gastownhall/gastown/blob/main/docs/design/scheduler.md
- https://github.com/gastownhall/gastown/blob/main/docs/design/witness-at-team-lead.md (Witness is a Claude session; 3-respawn crash-loop limit)
- https://github.com/gastownhall/gastown/blob/main/docs/glossary.md (GUPP, Boot every 5 min, Witness/Deacon definitions)
- https://github.com/gastownhall/gastown/blob/main/docs/reference.md (gt nudge / gt peek / gt escalate syntax)
- https://github.com/gastownhall/gastown/blob/main/internal/cmd/account.go and https://github.com/gastownhall/gastown/blob/main/internal/cmd/dnd.go
- https://github.com/gastownhall/gastown/branches/all (no branch newer than Jul 23 2026)
- https://github.com/gastownhall/gastown/commits/main
- https://github.com/gastownhall/gastown/discussions
- https://github.com/gastownhall/gastown/issues (Sep 2026 issues #4809, #4808, #4793, #4789, #4788, #4787)
- https://github.com/gastownhall/gastown/issues/1066 (rate-limit auto-resume, open since 2026-01-29)
- https://github.com/gastownhall/gastown/issues/3398, /issues/3660, /issues/4028, /issues/3147, /issues/2801, /issues/4787, /issues/4793
- https://github.com/gastownhall/gastown/pull/3253 (quota_dog merged 2026-03-27)
- https://github.com/gastownhall/gastown/pulls and https://github.com/gastownhall/gastown/pulls?q=is%3Apr+is%3Amerged+sort%3Aupdated-desc (104 open; last merge Jul 23 2026; 1,632 merged)
- https://github.com/gastownhall/gastown/tags and https://github.com/gastownhall/gastown/releases/tag/v1.2.1 (v1.2.1 Jun 6 2026, 304 commits since)
- https://github.com/gastownhall/gastown/tree/main/internal (package list: daemon, deacon, dog, nudge, quota, witness, tmux…)
- https://github.com/gastownhall/gastown/tree/main/internal/quota and https://github.com/gastownhall/gastown/blob/main/internal/quota/scan.go
- https://github.com/getpaseo/hub
- https://github.com/getpaseo/paseo
- https://github.com/getpaseo/paseo-relay
- https://github.com/getpaseo/paseo/blob/main/CLAUDE.md
- https://github.com/getpaseo/paseo/blob/main/LICENSE
- https://github.com/getpaseo/paseo/blob/main/SECURITY.md
- https://github.com/getpaseo/paseo/blob/main/docs/agent-lifecycle.md
- https://github.com/getpaseo/paseo/blob/main/docs/agent-stream-performance.md
- https://github.com/getpaseo/paseo/blob/main/docs/architecture.md
- https://github.com/getpaseo/paseo/blob/main/docs/glossary.md
- https://github.com/getpaseo/paseo/blob/main/docs/hub.md
- https://github.com/getpaseo/paseo/blob/main/docs/permissions.md
- https://github.com/getpaseo/paseo/blob/main/docs/plugins.md
- https://github.com/getpaseo/paseo/blob/main/docs/product.md
- https://github.com/getpaseo/paseo/blob/main/docs/terminal-activity.md
- https://github.com/getpaseo/paseo/blob/main/packages/server/package.json
- https://github.com/getpaseo/paseo/blob/main/packages/server/src/server/agent/agent-manager.ts
- https://github.com/getpaseo/paseo/blob/main/packages/server/src/server/agent/paseo-tool-policy.ts
- https://github.com/getpaseo/paseo/blob/main/packages/server/src/server/agent/permission-response.ts
- https://github.com/getpaseo/paseo/blob/main/packages/server/src/server/agent/providers/acp-agent.ts
- https://github.com/getpaseo/paseo/blob/main/packages/server/src/server/agent/providers/claude/feature-definitions.ts
- https://github.com/getpaseo/paseo/blob/main/packages/server/src/server/agent/providers/claude/hooks.ts
- https://github.com/getpaseo/paseo/blob/main/packages/server/src/server/agent/providers/claude/options.ts
- https://github.com/getpaseo/paseo/blob/main/packages/server/src/server/agent/providers/claude/query.ts
- https://github.com/getpaseo/paseo/blob/main/public-docs/claude-code.md
- https://github.com/getpaseo/paseo/blob/main/public-docs/cli.md
- https://github.com/getpaseo/paseo/blob/main/public-docs/configuration.md
- https://github.com/getpaseo/paseo/blob/main/public-docs/connectivity.md
- https://github.com/getpaseo/paseo/blob/main/public-docs/custom-providers.md
- https://github.com/getpaseo/paseo/blob/main/public-docs/docker.md
- https://github.com/getpaseo/paseo/blob/main/public-docs/hub/api.md
- https://github.com/getpaseo/paseo/blob/main/public-docs/hub/concepts.md
- https://github.com/getpaseo/paseo/blob/main/public-docs/hub/daemons.md
- https://github.com/getpaseo/paseo/blob/main/public-docs/hub/hosted.md
- https://github.com/getpaseo/paseo/blob/main/public-docs/hub/self-hosting/index.md
- https://github.com/getpaseo/paseo/blob/main/public-docs/hub/triggers/slack.md
- https://github.com/getpaseo/paseo/blob/main/public-docs/hub/workflows.md
- https://github.com/getpaseo/paseo/blob/main/public-docs/index.md
- https://github.com/getpaseo/paseo/blob/main/public-docs/mcp.md
- https://github.com/getpaseo/paseo/blob/main/public-docs/orchestration-workflows.md
- https://github.com/getpaseo/paseo/blob/main/public-docs/orchestration.md
- https://github.com/getpaseo/paseo/blob/main/public-docs/providers.md
- https://github.com/getpaseo/paseo/blob/main/public-docs/schedules.md
- https://github.com/getpaseo/paseo/blob/main/public-docs/sdk/events.md
- https://github.com/getpaseo/paseo/blob/main/public-docs/sdk/recipes.md
- https://github.com/getpaseo/paseo/blob/main/public-docs/skills.md
- https://github.com/getpaseo/paseo/blob/main/public-docs/supported-providers.md
- https://github.com/getpaseo/paseo/blob/main/public-docs/troubleshooting.md
- https://github.com/getpaseo/paseo/blob/main/public-docs/why.md
- https://github.com/getpaseo/paseo/blob/main/public-docs/workspaces.md
- https://github.com/getpaseo/paseo/blob/main/public-docs/worktrees.md
- https://github.com/getpaseo/paseo/commits/main
- https://github.com/getpaseo/paseo/issues/2982
- https://github.com/getpaseo/paseo/issues/3589
- https://github.com/getpaseo/paseo/issues/3960
- https://github.com/getpaseo/paseo/issues/4237
- https://github.com/getpaseo/paseo/issues?q=is%3Aissue+auto+approve+permission+OR+stuck+OR+idle+OR+supervise+OR+unattended
- https://github.com/getpaseo/paseo/issues?q=is%3Aissue+usage+limit+OR+quota+OR+%22rate+limit%22+OR+%22weekly+limit%22+OR+account
- https://github.com/getpaseo/paseo/pull/4092
- https://github.com/getpaseo/paseo/releases
- https://github.com/getpaseo/paseo/tree/main/packages/server/src/server/agent
- https://github.com/getpaseo/paseo/tree/main/packages/server/src/server/agent/providers
- https://github.com/getpaseo/paseo/tree/main/packages/server/src/server/agent/providers/claude
- https://github.com/gherghett/ClaudeCodePSymphony (21★; `claude --print --continue/--resume`, GitHub labels)
- https://github.com/giuliastro/harness-remote
- https://github.com/giuliastro/harness-remote/blob/main/LICENSE
- https://github.com/giuliastro/harness-remote/blob/main/REFERENCE.md
- https://github.com/giuliastro/harness-remote/blob/main/docs/DEPENDENCIES.md
- https://github.com/giuliastro/harness-remote/blob/main/docs/HARNESS_3_ROADMAP.md
- https://github.com/giuliastro/harness-remote/blob/main/docs/QUICK_START.md
- https://github.com/giuliastro/harness-remote/blob/main/docs/V3_BACKEND_AUDIT_REAL_HARNESS_VALIDATION.md
- https://github.com/giuliastro/harness-remote/blob/main/docs/V3_CLAUDE_PRODUCT_UI_AUDIT.md
- https://github.com/giuliastro/harness-remote/blob/main/docs/V3_HARNESS_CAPABILITY_MATRIX.md
- https://github.com/giuliastro/harness-remote/commits/main
- https://github.com/giuliastro/harness-remote/commits/main?since=2025-01-01&until=2025-12-31
- https://github.com/giuliastro/harness-remote/commits/main?until=2026-03-01
- https://github.com/giuliastro/harness-remote/issues/362
- https://github.com/giuliastro/harness-remote/issues?q=is%3Aissue
- https://github.com/giuliastro/harness-remote/releases
- https://github.com/giuliastro/harness-remote/releases/tag/v1.0.0
- https://github.com/giuliastro/harness-remote/releases?page=2
- https://github.com/giuliastro/harness-remote/releases?page=4
- https://github.com/giuliastro/harness-remote/tree/main/.github/workflows
- https://github.com/giuliastro/harness-remote/tree/main/bridge/src
- https://github.com/giuliastro/harness-remote/tree/main/docs
- https://github.com/giuliastro/harness-remote/tree/main/web/src
- https://github.com/giuliastro?tab=repositories
- https://github.com/gsxdsm/awesome-paperclip/blob/main/README.md
- https://github.com/haotool/claude-swap
- https://github.com/herdrdev/herdr
- https://github.com/herdrdev/herdr/blob/master/CHANGELOG.md
- https://github.com/herdrdev/herdr/blob/master/LICENSE
- https://github.com/herdrdev/herdr/blob/master/README.md
- https://github.com/herdrdev/herdr/blob/master/docs/next/api/herdr-api.schema.json
- https://github.com/herdrdev/herdr/blob/master/docs/versions/0.8.0/website/src/content/docs/agent-automation.mdx
- https://github.com/herdrdev/herdr/blob/master/docs/versions/0.8.0/website/src/content/docs/agents.mdx
- https://github.com/herdrdev/herdr/blob/master/docs/versions/0.8.0/website/src/content/docs/persistence-remote.mdx
- https://github.com/herdrdev/herdr/blob/master/docs/versions/0.8.0/website/src/content/docs/plugins.mdx
- https://github.com/herdrdev/herdr/blob/master/docs/versions/0.8.0/website/src/content/docs/socket-api.mdx
- https://github.com/herdrdev/herdr/blob/master/skills/herdr/SKILL.md
- https://github.com/herdrdev/herdr/commits/master
- https://github.com/herdrdev/herdr/issues
- https://github.com/herdrdev/herdr/issues/3530
- https://github.com/herdrdev/herdr/issues/3587
- https://github.com/herdrdev/herdr/issues/3621
- https://github.com/herdrdev/herdr/issues/4
- https://github.com/herdrdev/herdr/issues/726
- https://github.com/herdrdev/herdr/releases
- https://github.com/herdrdev/herdr/releases/tag/v0.8.0
- https://github.com/herdrdev/herdr/tags?after=v0.2.3
- https://github.com/herdrdev/herdr/tree/master
- https://github.com/hesreallyhim/awesome-claude-code/issues/713
- https://github.com/iamhouser/herdr-claude-usage-multi
- https://github.com/kdlbs/kandev
- https://github.com/kdlbs/kandev/commits/main
- https://github.com/manaflow-ai/cmux
- https://github.com/manaflow-ai/cmux/blob/main/LICENSE
- https://github.com/manaflow-ai/cmux/commits/main
- https://github.com/manaflow-ai/cmux/issues/2322
- https://github.com/manaflow-ai/cmux/releases.atom
- https://github.com/mixpeek/amux
- https://github.com/mixpeek/amux/blob/main/.claude/rules/ethos.md
- https://github.com/mixpeek/amux/blob/main/CLAUDE.md
- https://github.com/mixpeek/amux/blob/main/LICENSE
- https://github.com/mixpeek/amux/blob/main/README.md
- https://github.com/mixpeek/amux/blob/main/REMOTE.md
- https://github.com/mixpeek/amux/blob/main/SECURITY.md
- https://github.com/mixpeek/amux/blob/main/crates/amux-server/src/api/messages.rs
- https://github.com/mixpeek/amux/blob/main/crates/amux-server/src/api/schedules.rs
- https://github.com/mixpeek/amux/blob/main/crates/amux-server/src/api/sessions_legacy.rs
- https://github.com/mixpeek/amux/blob/main/crates/amux-server/src/api/usage.rs
- https://github.com/mixpeek/amux/blob/main/crates/amux-server/src/api/workers.rs
- https://github.com/mixpeek/amux/blob/main/crates/amux-server/src/backend/adapter.rs
- https://github.com/mixpeek/amux/blob/main/crates/amux-server/src/backend/tmux.rs
- https://github.com/mixpeek/amux/blob/main/crates/amux-server/src/orchestrator/compaction.rs
- https://github.com/mixpeek/amux/blob/main/crates/amux-server/src/orchestrator/mod.rs
- https://github.com/mixpeek/amux/blob/main/crates/amux-server/src/orchestrator/scan.rs
- https://github.com/mixpeek/amux/blob/main/crates/amux-server/src/runtime_jobs/board_drive.rs
- https://github.com/mixpeek/amux/blob/main/crates/amux-server/src/runtime_jobs/context_health.rs
- https://github.com/mixpeek/amux/blob/main/crates/amux-server/src/runtime_jobs/ghost_rescue.rs
- https://github.com/mixpeek/amux/blob/main/crates/amux-server/src/runtime_jobs/mod.rs
- https://github.com/mixpeek/amux/blob/main/crates/amux-server/src/runtime_jobs/queue_disposition.rs
- https://github.com/mixpeek/amux/blob/main/crates/amux-server/src/runtime_jobs/telegram_relay.rs
- https://github.com/mixpeek/amux/blob/main/crates/amux-server/src/runtime_jobs/token_ledger.rs
- https://github.com/mixpeek/amux/blob/main/docs/automations.md
- https://github.com/mixpeek/amux/blob/main/docs/guide.md
- https://github.com/mixpeek/amux/blob/main/docs/perf-baseline.json
- https://github.com/mixpeek/amux/blob/main/docs/provider-parity.md
- https://github.com/mixpeek/amux/blob/main/docs/release-notes/notes.json
- https://github.com/mixpeek/amux/blob/main/frustrations.md
- https://github.com/mixpeek/amux/commits/main
- https://github.com/mixpeek/amux/commits/main?until=2026-02-17
- https://github.com/mixpeek/amux/commits/main?until=2026-02-18
- https://github.com/mixpeek/amux/issues
- https://github.com/mixpeek/amux/issues/46
- https://github.com/mixpeek/amux/issues/92
- https://github.com/mixpeek/amux/releases
- https://github.com/mixpeek/amux/tags
- https://github.com/mixpeek/amux/tree/main/templates
- https://github.com/mscalessio/symphony-claude (Apache-2.0, 11★; TypeScript, Claude Code only)
- https://github.com/multica-ai
- https://github.com/multica-ai/multica
- https://github.com/multica-ai/multica/blob/main/CLI_AND_DAEMON.md
- https://github.com/multica-ai/multica/blob/main/LICENSE
- https://github.com/multica-ai/multica/blob/main/README.md
- https://github.com/multica-ai/multica/blob/main/SELF_HOSTING.md
- https://github.com/multica-ai/multica/blob/main/server/internal/daemon/daemon.go
- https://github.com/multica-ai/multica/blob/main/server/internal/dispatch/reason.go
- https://github.com/multica-ai/multica/blob/main/server/pkg/agent/claude.go
- https://github.com/multica-ai/multica/commits/main
- https://github.com/multica-ai/multica/commits/v0.1.0
- https://github.com/multica-ai/multica/issues
- https://github.com/multica-ai/multica/issues/1326
- https://github.com/multica-ai/multica/issues/1911
- https://github.com/multica-ai/multica/issues/2563
- https://github.com/multica-ai/multica/issues/2649
- https://github.com/multica-ai/multica/issues/3144
- https://github.com/multica-ai/multica/issues/3187
- https://github.com/multica-ai/multica/issues/4072
- https://github.com/multica-ai/multica/issues/4073
- https://github.com/multica-ai/multica/issues/7998
- https://github.com/multica-ai/multica/issues/8039
- https://github.com/multica-ai/multica/releases
- https://github.com/multica-ai/multica/releases/tag/v0.1.0
- https://github.com/multica-ai/multica/tree/main/server/internal
- https://github.com/multica-ai/multica/tree/main/server/internal/integrations
- https://github.com/multica-ai/multica/tree/main/server/internal/integrations/slack
- https://github.com/multica-ai/multica/tree/main/server/pkg/agent
- https://github.com/mvanhorn/paperclip-plugin-slack
- https://github.com/njbrake/agent-of-empires
- https://github.com/njbrake/agent-of-empires/commits/main
- https://github.com/no-human-ai/no_human
- https://github.com/no-human-ai/no_human/commits/main
- https://github.com/no-human-ai/no_human/issues?q=is%3Aissue
- https://github.com/no-human-ai/no_human/releases
- https://github.com/no-human-ai/no_human/tree/main/src/no_human
- https://github.com/no-human-ai/no_human/tree/main/src/no_human/agent
- https://github.com/no-human-ai/no_human/tree/main/src/no_human/core
- https://github.com/odysseus0/symphony (82★ fork; notes upstream sandbox default 'silently breaks the entire flow')
- https://github.com/ogulcancelik/herdr
- https://github.com/omnigent-ai
- https://github.com/omnigent-ai/omnigent
- https://github.com/omnigent-ai/omnigent-site
- https://github.com/omnigent-ai/omnigent-site/tree/main/app
- https://github.com/omnigent-ai/omnigent/commits/main
- https://github.com/omnigent-ai/omnigent/issues
- https://github.com/omnigent-ai/omnigent/issues/2003
- https://github.com/omnigent-ai/omnigent/issues/4648
- https://github.com/omnigent-ai/omnigent/issues/4889
- https://github.com/omnigent-ai/omnigent/issues/5169
- https://github.com/omnigent-ai/omnigent/issues/5205
- https://github.com/omnigent-ai/omnigent/issues/5289
- https://github.com/omnigent-ai/omnigent/issues/5667
- https://github.com/omnigent-ai/omnigent/issues/5693
- https://github.com/omnigent-ai/omnigent/issues/5802
- https://github.com/omnigent-ai/omnigent/issues/5902
- https://github.com/omnigent-ai/omnigent/issues/5914
- https://github.com/omnigent-ai/omnigent/issues/5975
- https://github.com/omnigent-ai/omnigent/issues/6199
- https://github.com/omnigent-ai/omnigent/issues/6271
- https://github.com/omnigent-ai/omnigent/issues/6315
- https://github.com/omnigent-ai/omnigent/issues?q=is%3Aissue+%22audit+log%22+OR+%22audit+trail%22
- https://github.com/omnigent-ai/omnigent/issues?q=is%3Aissue+%22auto-continue%22+OR+nudge+OR+watchdog+OR+unattended+OR+%22keep+going%22+OR+babysit
- https://github.com/omnigent-ai/omnigent/issues?q=is%3Aissue+stuck+OR+hang+OR+hung+OR+idle+OR+stall
- https://github.com/omnigent-ai/omnigent/releases
- https://github.com/omnigent-ai/omnigent/releases/tag/v0.10.0
- https://github.com/omnigent-ai/omnigent/releases/tag/v0.11.0
- https://github.com/omnigent-ai/omnigent/releases/tag/v0.12.0
- https://github.com/omnigent-ai/omnigent/releases/tag/v0.2.0
- https://github.com/omnigent-ai/omnigent/releases?page=2
- https://github.com/omnigent-ai/omnigent/releases?page=3
- https://github.com/omnigent-ai/omnigent/tree/main/docs
- https://github.com/omnigent-ai/omnigent/tree/main/examples/polly
- https://github.com/omnigent-ai/omnigent/tree/main/examples/polly/agents
- https://github.com/omnigent-ai/omnigent/tree/main/examples/polly/skills
- https://github.com/omnigent-ai/omnigent/tree/main/omnigent
- https://github.com/openai/symphony (README, header stats: 27.0k stars, 2.8k forks, 177 watchers, 44 commits; 'low-key engineering preview for testing in trusted environments')
- https://github.com/openai/symphony/blob/main/LICENSE (Apache License 2.0)
- https://github.com/openai/symphony/blob/main/SPEC.md (fetched twice: loop, state machine, timeouts, backoff, hot-reload, persistence, blocked handling, telemetry, 'MUST speak a compatible app-server protocol over stdio')
- https://github.com/openai/symphony/blob/main/elixir/AGENTS.md
- https://github.com/openai/symphony/blob/main/elixir/README.md ('prototype software intended for evaluation only'; approval_policy default; blocked-issue semantics; dashboard/JSON API; SSH e2e)
- https://github.com/openai/symphony/blob/main/elixir/WORKFLOW.md (front matter; completion bar; Human Review → human moves to Merging → land skill; Rework = start over; attempt = resume)
- https://github.com/openai/symphony/blob/main/elixir/lib/symphony_elixir/orchestrator.ex (~1,990 lines; reconcile_stalled_running_issues/1, schedule_issue_retry/4, block_issue_from_entry/4 'No automatic reply sent', select_worker_host/2, in-memory State)
- https://github.com/openai/symphony/commits/main and /commits/main?until=2026-03-31 (Aug 12, 2026 latest; Jul 18–24, 2026 release burst; Mar 4, 2026 first commit)
- https://github.com/openai/symphony/issues (0 open; 'Issue creation is restricted')
- https://github.com/openai/symphony/pulls (8 open / 70 closed; #82 claim lease heartbeat, #60 persist token usage, #58 sandbox policy)
- https://github.com/openai/symphony/releases (v0.0.1, v0.0.2 — summariser mis-guessed year 2024; corrected to 2026 from commit headers)
- https://github.com/openai/symphony/tree/main/.codex and /tree/main/.codex/skills (skills: commit, debug, land, linear, pull, push, release)
- https://github.com/openai/symphony/tree/main/docs and /blob/main/docs/symphony-smoke-board-review.md (placeholder smoke-test notes)
- https://github.com/openai/symphony/tree/main/elixir and /tree/main/elixir/lib/symphony_elixir and /tree/main/elixir/lib/symphony_elixir/codex (module list: orchestrator.ex, agent_runner.ex, ssh.ex, status_dashboard.ex, http_server.ex, tracker/*, codex/app_server.ex, codex/dynamic_tool.ex)
- https://github.com/paperclipai
- https://github.com/paperclipai/paperclip
- https://github.com/paperclipai/paperclip/blob/master/LICENSE
- https://github.com/paperclipai/paperclip/blob/master/README.md
- https://github.com/paperclipai/paperclip/blob/master/doc/PRODUCT.md
- https://github.com/paperclipai/paperclip/blob/master/doc/SPEC.md
- https://github.com/paperclipai/paperclip/blob/master/docs/adapters/claude-local.md
- https://github.com/paperclipai/paperclip/blob/master/docs/adapters/overview.md
- https://github.com/paperclipai/paperclip/blob/master/docs/agents-runtime.md
- https://github.com/paperclipai/paperclip/blob/master/docs/built-in-agents.md
- https://github.com/paperclipai/paperclip/blob/master/docs/deploy/deployment-modes.md
- https://github.com/paperclipai/paperclip/blob/master/docs/guides/agent-developer/cost-reporting.md
- https://github.com/paperclipai/paperclip/blob/master/docs/guides/agent-developer/handling-approvals.md
- https://github.com/paperclipai/paperclip/blob/master/docs/guides/agent-developer/heartbeat-protocol.md
- https://github.com/paperclipai/paperclip/blob/master/docs/guides/agent-developer/how-agents-work.md
- https://github.com/paperclipai/paperclip/blob/master/docs/guides/board-operator/approvals.md
- https://github.com/paperclipai/paperclip/blob/master/docs/guides/board-operator/costs-and-budgets.md
- https://github.com/paperclipai/paperclip/blob/master/docs/guides/board-operator/execution-workspaces-and-runtime-services.md
- https://github.com/paperclipai/paperclip/blob/master/docs/guides/board-operator/managing-agents.md
- https://github.com/paperclipai/paperclip/blob/master/docs/guides/board-operator/managing-tasks.md
- https://github.com/paperclipai/paperclip/blob/master/docs/guides/execution-policy.md
- https://github.com/paperclipai/paperclip/blob/master/packages/adapters/claude-local/src/cli/quota-probe.ts
- https://github.com/paperclipai/paperclip/blob/master/packages/adapters/claude-local/src/server/acp.ts
- https://github.com/paperclipai/paperclip/blob/master/packages/adapters/claude-local/src/server/execute.ts
- https://github.com/paperclipai/paperclip/blob/master/packages/adapters/claude-local/src/server/permissions.ts
- https://github.com/paperclipai/paperclip/blob/master/packages/adapters/claude-local/src/server/quota.ts
- https://github.com/paperclipai/paperclip/blob/master/packages/paperclip-runner/README.md
- https://github.com/paperclipai/paperclip/commits/master
- https://github.com/paperclipai/paperclip/discussions/2698
- https://github.com/paperclipai/paperclip/discussions/787
- https://github.com/paperclipai/paperclip/issues
- https://github.com/paperclipai/paperclip/issues/2014
- https://github.com/paperclipai/paperclip/issues/3401
- https://github.com/paperclipai/paperclip/releases
- https://github.com/paperclipai/paperclip/releases/tag/v2026.626.0
- https://github.com/paperclipai/paperclip/releases/tag/v2026.720.0
- https://github.com/paperclipai/paperclip/releases/tag/v2026.722.0
- https://github.com/paperclipai/paperclip/releases/tag/v2026.817.0
- https://github.com/paperclipai/paperclip/releases/tag/v2026.831.0
- https://github.com/paperclipai/paperclip/tree/master/packages/adapters
- https://github.com/primeline-ai/claude-tmux-orchestration
- https://github.com/razzant/claudexor
- https://github.com/razzant/claudexor/blob/main/LICENSE
- https://github.com/razzant/claudexor/commits/main
- https://github.com/realiti4/claude-swap
- https://github.com/realiti4/claude-swap/blob/main/LICENSE
- https://github.com/realiti4/claude-swap/blob/main/README.md
- https://github.com/realiti4/claude-swap/blob/main/src/claude_swap/autoswitch.py
- https://github.com/realiti4/claude-swap/blob/main/src/claude_swap/claude_locks.py
- https://github.com/realiti4/claude-swap/blob/main/src/claude_swap/oauth.py
- https://github.com/realiti4/claude-swap/blob/main/src/claude_swap/poll_policy.py
- https://github.com/realiti4/claude-swap/blob/main/src/claude_swap/process_detection.py
- https://github.com/realiti4/claude-swap/blob/main/src/claude_swap/settings.py
- https://github.com/realiti4/claude-swap/blob/main/src/claude_swap/switcher.py
- https://github.com/realiti4/claude-swap/commits/main
- https://github.com/realiti4/claude-swap/issues/306
- https://github.com/realiti4/claude-swap/issues?q=is%3Aissue
- https://github.com/realiti4/claude-swap/releases
- https://github.com/realiti4/claude-swap/releases/tag/v0.26.0
- https://github.com/realiti4/claude-swap/tree/main/src/claude_swap
- https://github.com/router-for-me/CLIProxyAPI
- https://github.com/router-for-me/CLIProxyAPI/commits/main
- https://github.com/router-for-me/CLIProxyAPI/releases
- https://github.com/slopus/happy
- https://github.com/slopus/happy/blob/main/LICENSE
- https://github.com/slopus/happy/commits/main
- https://github.com/slopus/happy/issues/1735
- https://github.com/slopus/happy/issues?q=is%3Aissue+sort%3Aupdated-desc
- https://github.com/slopus/happy/tree/main/packages/happy-cli
- https://github.com/slopus/happy/tree/main/packages/happy-cli/src/claude
- https://github.com/slopus/happy/tree/main/packages/happy-server
- https://github.com/sst/opencode
- https://github.com/sst/opencode/issues/18242
- https://github.com/sst/opencode/issues/18362
- https://github.com/sst/opencode/issues/22333
- https://github.com/sst/opencode/issues/29098
- https://github.com/stablyai/orca
- https://github.com/stablyai/orca/blob/main/LICENSE
- https://github.com/stablyai/orca/commits/main
- https://github.com/stablyai/orca/issues/13488
- https://github.com/stablyai/orca/issues/15190
- https://github.com/stablyai/orca/issues/16095
- https://github.com/stablyai/orca/issues/17066
- https://github.com/stablyai/orca/issues/18368
- https://github.com/stablyai/orca/issues/7748
- https://github.com/stablyai/orca/pull/16904
- https://github.com/stablyai/orca/releases
- https://github.com/stablyai/orca/releases.atom
- https://github.com/stablyai/orca/releases/tag/v1.4.192
- https://github.com/stablyai/orca/tree/main/native
- https://github.com/stablyai/orca/tree/main/src/cli
- https://github.com/stablyai/orca/tree/main/src/main
- https://github.com/stablyai/orca/tree/main/src/main/agent-hooks
- https://github.com/stablyai/orca/tree/main/src/main/automations
- https://github.com/stablyai/orca/tree/main/src/main/claude-accounts
- https://github.com/stablyai/orca/tree/main/src/main/daemon
- https://github.com/stablyai/orca/tree/main/src/main/hang-watchdog
- https://github.com/stablyai/orca/tree/main/src/main/pty
- https://github.com/steveyegge/gastown/commits/main and https://github.com/gastownhall/gastown/commits/main?since=2026-08-01 (last commit Jul 23 2026; no commits since Aug 1)
- https://github.com/sumansid/clode-app-server (MIT, 35★; Claude Code behind Codex-compatible JSON-RPC)
- https://github.com/superset-sh/superset
- https://github.com/superset-sh/superset/blob/main/LICENSE.md
- https://github.com/superset-sh/superset/commits/main
- https://github.com/superset-sh/superset/releases
- https://github.com/superset-sh/superset/releases.atom
- https://github.com/terafin/herdr-restart-always
- https://github.com/trilliverse/claude-switch (via search snippet)
- https://github.com/vantt/herdr-go
- https://github.com/waskosky/agent-cli-farm
- https://github.com/yigitkonur/awesome-herdr/blob/main/README.md
- https://herdr.dev/blog/ten-agents-three-clients-95-percent-less-cpu/ (egress-blocked; numbers via search snippet and x.com/herdrdev/status/2084361182983463205)
- https://herdr.dev/docs/agent-automation/ and https://herdr.dev/docs/socket-api/ (egress-blocked; in-repo docs/versions/0.8.0 mirror used instead)
- https://lalatenduswain.medium.com/claude-code-remote-control-in-2026-how-to-control-your-local-terminal-from-any-device-575fca4ab0a1
- https://multica.ai/docs (egress-blocked; docs snippets via search: /docs/squads, /docs/autopilots, /docs/tasks, /docs/daemon-runtimes, /docs/slack-bot-integration, /docs/troubleshooting)
- https://news.ycombinator.com/item?id=46572032 (egress-blocked)
- https://news.ycombinator.com/item?id=46993479 (egress-blocked)
- https://news.ycombinator.com/item?id=47104424 (egress-blocked; search snippet only)
- https://news.ycombinator.com/item?id=47363707 (egress-blocked; search snippet only)
- https://news.ycombinator.com/item?id=48714802 (egress-blocked)
- https://news.ycombinator.com/item?id=49111019 (egress-blocked)
- https://news.ycombinator.com/item?id=49201003 (egress-blocked, as were hn.algolia.com / hnrss.org / zeli.app mirrors; title only via search)
- https://ohmyclaudecode.com/ and https://oh-my-claudecode.dev/ (egress-blocked; '3x faster' / '3-5x' claims via search snippets)
- https://openai.com/index/open-source-codex-orchestration-symphony/ (Symphony comparison context from WebSearch)
- https://piunikaweb.com/2026/02/19/anthropic-claude-max-ban-agent-sdk-clarification/ (egress-blocked; search snippet only)
- https://pkarnal.com/blog/open-sourcing-agent-orchestrator (egress-blocked)
- https://pkg.go.dev/github.com/gastownhall/gascity/cmd/gc/dashboard
- https://play.google.com/store/apps/details?id=sh.paseo (egress-blocked)
- https://pypi.org/project/claude-swap/
- https://pypi.org/project/cli-agent-orchestrator/
- https://pypi.org/project/no-human/ (unreachable via fetch — JS-only page)
- https://raw.githubusercontent.com/AliHamzaAzam/repomon/main/crates/repomon-mcp/src/agent.rs
- https://raw.githubusercontent.com/AliHamzaAzam/repomon/main/crates/repomon-mcp/src/policy.rs
- https://raw.githubusercontent.com/AliHamzaAzam/repomon/main/crates/repomon-mcp/src/server.rs
- https://raw.githubusercontent.com/Dicklesworthstone/claude_code_agent_farm/main/README.md
- https://raw.githubusercontent.com/Dicklesworthstone/claude_code_agent_farm/main/claude_code_agent_farm.py
- https://raw.githubusercontent.com/Dicklesworthstone/ntm/main/README.md
- https://raw.githubusercontent.com/Untrivial-ai/agent-orchestrator/main/README.md
- https://raw.githubusercontent.com/Untrivial-ai/agent-orchestrator/main/backend/internal/adapters/agent/activitystate/activitystate.go
- https://raw.githubusercontent.com/Untrivial-ai/agent-orchestrator/main/backend/internal/adapters/agent/claudecode/activity.go
- https://raw.githubusercontent.com/Untrivial-ai/agent-orchestrator/main/backend/internal/adapters/agent/claudecode/claudecode.go
- https://raw.githubusercontent.com/Untrivial-ai/agent-orchestrator/main/backend/internal/adapters/agent/claudecode/hooks.go
- https://raw.githubusercontent.com/Untrivial-ai/agent-orchestrator/main/backend/internal/adapters/agent/claudecode/terminal_surface.go
- https://raw.githubusercontent.com/Untrivial-ai/agent-orchestrator/main/backend/internal/autoreview/coordinator.go
- https://raw.githubusercontent.com/Untrivial-ai/agent-orchestrator/main/backend/internal/domain/activity.go
- https://raw.githubusercontent.com/Untrivial-ai/agent-orchestrator/main/backend/internal/domain/codex_account_switch.go
- https://raw.githubusercontent.com/Untrivial-ai/agent-orchestrator/main/backend/internal/domain/session.go
- https://raw.githubusercontent.com/Untrivial-ai/agent-orchestrator/main/backend/internal/domain/status.go
- https://raw.githubusercontent.com/Untrivial-ai/agent-orchestrator/main/backend/internal/domain/usage.go
- https://raw.githubusercontent.com/Untrivial-ai/agent-orchestrator/main/backend/internal/httpd/controllers/usage.go
- https://raw.githubusercontent.com/Untrivial-ai/agent-orchestrator/main/backend/internal/lifecycle/manager.go
- https://raw.githubusercontent.com/Untrivial-ai/agent-orchestrator/main/backend/internal/lifecycle/reactions.go
- https://raw.githubusercontent.com/Untrivial-ai/agent-orchestrator/main/backend/internal/notify/manager.go
- https://raw.githubusercontent.com/Untrivial-ai/agent-orchestrator/main/backend/internal/observe/reaper/reaper.go
- https://raw.githubusercontent.com/Untrivial-ai/agent-orchestrator/main/backend/internal/session_manager/chat_spawn.go
- https://raw.githubusercontent.com/Untrivial-ai/agent-orchestrator/main/backend/internal/session_manager/manager.go
- https://raw.githubusercontent.com/Untrivial-ai/agent-orchestrator/main/backend/internal/session_manager/message_delivery.go
- https://raw.githubusercontent.com/Untrivial-ai/agent-orchestrator/main/backend/internal/session_manager/prompt.go
- https://raw.githubusercontent.com/Untrivial-ai/agent-orchestrator/main/backend/internal/sessionguard/guard.go
- https://raw.githubusercontent.com/Untrivial-ai/agent-orchestrator/main/backend/internal/skillassets/using-ao/SKILL.md
- https://raw.githubusercontent.com/Untrivial-ai/agent-orchestrator/main/backend/internal/skillassets/using-ao/commands/orchestrator.md
- https://raw.githubusercontent.com/Untrivial-ai/agent-orchestrator/main/backend/internal/skillassets/using-ao/commands/send.md
- https://raw.githubusercontent.com/Untrivial-ai/agent-orchestrator/main/backend/internal/skillassets/using-ao/commands/spawn.md
- https://raw.githubusercontent.com/Wei-Shaw/sub2api/main/README.md
- https://raw.githubusercontent.com/Yeachan-Heo/oh-my-claudecode/main/README.md
- https://raw.githubusercontent.com/Yeachan-Heo/oh-my-claudecode/main/src/features/continuation-enforcement.ts
- https://raw.githubusercontent.com/Yeachan-Heo/oh-my-claudecode/main/src/features/rate-limit-wait/rate-limit-monitor.ts
- https://raw.githubusercontent.com/Yeachan-Heo/oh-my-claudecode/main/src/features/rate-limit-wait/tmux-detector.ts
- https://raw.githubusercontent.com/Yeachan-Heo/oh-my-claudecode/main/src/hud/usage-api.ts
- https://raw.githubusercontent.com/Yeachan-Heo/oh-my-claudecode/main/src/team/model-contract.ts
- https://raw.githubusercontent.com/Yeachan-Heo/oh-my-claudecode/main/src/team/runtime-cli.ts
- https://raw.githubusercontent.com/Yeachan-Heo/oh-my-claudecode/main/src/team/runtime-flags.ts
- https://raw.githubusercontent.com/Yeachan-Heo/oh-my-claudecode/main/src/team/runtime-v2.ts
- https://raw.githubusercontent.com/Yeachan-Heo/oh-my-claudecode/main/src/team/tmux-session.ts
- https://raw.githubusercontent.com/anthropics/claude-code/main/CHANGELOG.md
- https://raw.githubusercontent.com/anthropics/claude-code/main/CHANGELOG.md (entries 2.1.234, 2.1.236, 2.1.238, 2.1.243, 2.1.247, 2.1.248, 2.1.250, 2.1.251, 2.1.257, 2.1.260)
- https://raw.githubusercontent.com/anthropics/claude-code/main/README.md (install commands; npm package deprecated in favour of native installer)
- https://raw.githubusercontent.com/asheshgoplani/agent-deck/main/.github/workflows/telegram-reliability.yml
- https://raw.githubusercontent.com/asheshgoplani/agent-deck/main/CHANGELOG.md
- https://raw.githubusercontent.com/asheshgoplani/agent-deck/main/CODEOWNERS
- https://raw.githubusercontent.com/asheshgoplani/agent-deck/main/CONTRIBUTING.md
- https://raw.githubusercontent.com/asheshgoplani/agent-deck/main/LICENSE
- https://raw.githubusercontent.com/asheshgoplani/agent-deck/main/RESULTS.md
- https://raw.githubusercontent.com/asheshgoplani/agent-deck/main/SECURITY.md
- https://raw.githubusercontent.com/asheshgoplani/agent-deck/main/cmd/agent-deck/conductor_cmd.go
- https://raw.githubusercontent.com/asheshgoplani/agent-deck/main/cmd/agent-deck/hook_children_context.go
- https://raw.githubusercontent.com/asheshgoplani/agent-deck/main/cmd/agent-deck/hook_handler.go
- https://raw.githubusercontent.com/asheshgoplani/agent-deck/main/cmd/agent-deck/session_cmd.go
- https://raw.githubusercontent.com/asheshgoplani/agent-deck/main/conductor/conductor-claude.md
- https://raw.githubusercontent.com/asheshgoplani/agent-deck/main/docs/COMMAND-CENTER.md
- https://raw.githubusercontent.com/asheshgoplani/agent-deck/main/docs/conductor/README.md
- https://raw.githubusercontent.com/asheshgoplani/agent-deck/main/docs/conductor/slack.md
- https://raw.githubusercontent.com/asheshgoplani/agent-deck/main/docs/conductor/telegram.md
- https://raw.githubusercontent.com/asheshgoplani/agent-deck/main/docs/perf-budget-suite.md
- https://raw.githubusercontent.com/asheshgoplani/agent-deck/main/docs/tmux-reaper.md
- https://raw.githubusercontent.com/asheshgoplani/agent-deck/main/docs/verification/README.md
- https://raw.githubusercontent.com/asheshgoplani/agent-deck/main/documentation/WATCHDOG.md
- https://raw.githubusercontent.com/asheshgoplani/agent-deck/main/documentation/WATCHERS.md
- https://raw.githubusercontent.com/asheshgoplani/agent-deck/main/internal/costs/budget.go
- https://raw.githubusercontent.com/asheshgoplani/agent-deck/main/internal/credrefresh/daemon.go
- https://raw.githubusercontent.com/asheshgoplani/agent-deck/main/internal/credrefresh/refresh.go
- https://raw.githubusercontent.com/asheshgoplani/agent-deck/main/internal/fleet/authgate.go
- https://raw.githubusercontent.com/asheshgoplani/agent-deck/main/internal/selfheal/policy.go
- https://raw.githubusercontent.com/asheshgoplani/agent-deck/main/internal/selfheal/selfheal.go
- https://raw.githubusercontent.com/asheshgoplani/agent-deck/main/internal/send/deferbusy.go
- https://raw.githubusercontent.com/asheshgoplani/agent-deck/main/internal/send/guard.go
- https://raw.githubusercontent.com/asheshgoplani/agent-deck/main/internal/send/ready.go
- https://raw.githubusercontent.com/asheshgoplani/agent-deck/main/internal/send/send.go
- https://raw.githubusercontent.com/asheshgoplani/agent-deck/main/internal/send/suggestion.go
- https://raw.githubusercontent.com/asheshgoplani/agent-deck/main/internal/session/auth_hold.go
- https://raw.githubusercontent.com/asheshgoplani/agent-deck/main/internal/session/claude_hooks.go
- https://raw.githubusercontent.com/asheshgoplani/agent-deck/main/internal/session/claude_resume_picker.go
- https://raw.githubusercontent.com/asheshgoplani/agent-deck/main/internal/session/claude_trust.go
- https://raw.githubusercontent.com/asheshgoplani/agent-deck/main/internal/session/conductor.go
- https://raw.githubusercontent.com/asheshgoplani/agent-deck/main/internal/session/conductor_bridge.py
- https://raw.githubusercontent.com/asheshgoplani/agent-deck/main/internal/session/conductor_templates.go
- https://raw.githubusercontent.com/asheshgoplani/agent-deck/main/internal/session/instance.go
- https://raw.githubusercontent.com/asheshgoplani/agent-deck/main/internal/session/transition_notifier.go
- https://raw.githubusercontent.com/asheshgoplani/agent-deck/main/internal/sessionstatus/sessionstatus.go
- https://raw.githubusercontent.com/asheshgoplani/agent-deck/main/internal/web/auth.go
- https://raw.githubusercontent.com/asheshgoplani/agent-deck/main/internal/web/handlers_command_center.go
- https://raw.githubusercontent.com/asheshgoplani/agent-deck/main/internal/web/terminal_bridge.go
- https://raw.githubusercontent.com/asheshgoplani/agent-deck/main/scripts/verify-notifier-async.sh
- https://raw.githubusercontent.com/asheshgoplani/agent-deck/main/scripts/watchdog/DESIGN.md
- https://raw.githubusercontent.com/asheshgoplani/agent-deck/main/scripts/watchdog/test_watchdog.py
- https://raw.githubusercontent.com/asheshgoplani/agent-deck/main/scripts/watchdog/watchdog.py
- https://raw.githubusercontent.com/asheshgoplani/agent-deck/main/skills/agent-deck/references/cli-reference.md
- https://raw.githubusercontent.com/asheshgoplani/agent-deck/main/skills/agent-deck/references/config-reference.md
- https://raw.githubusercontent.com/asheshgoplani/agent-deck/main/skills/agent-deck/references/troubleshooting.md
- https://raw.githubusercontent.com/awslabs/cli-agent-orchestrator/main/README.md
- https://raw.githubusercontent.com/awslabs/cli-agent-orchestrator/main/src/cli_agent_orchestrator/agent_store/code_supervisor.md
- https://raw.githubusercontent.com/awslabs/cli-agent-orchestrator/main/src/cli_agent_orchestrator/api/main.py
- https://raw.githubusercontent.com/awslabs/cli-agent-orchestrator/main/src/cli_agent_orchestrator/cli/commands/launch.py
- https://raw.githubusercontent.com/awslabs/cli-agent-orchestrator/main/src/cli_agent_orchestrator/clients/tmux.py
- https://raw.githubusercontent.com/awslabs/cli-agent-orchestrator/main/src/cli_agent_orchestrator/constants.py
- https://raw.githubusercontent.com/awslabs/cli-agent-orchestrator/main/src/cli_agent_orchestrator/mcp_server/server.py
- https://raw.githubusercontent.com/awslabs/cli-agent-orchestrator/main/src/cli_agent_orchestrator/ops_mcp_server/server.py
- https://raw.githubusercontent.com/awslabs/cli-agent-orchestrator/main/src/cli_agent_orchestrator/providers/claude_code.py
- https://raw.githubusercontent.com/awslabs/cli-agent-orchestrator/main/src/cli_agent_orchestrator/services/agent_step.py
- https://raw.githubusercontent.com/awslabs/cli-agent-orchestrator/main/src/cli_agent_orchestrator/services/audit_log.py
- https://raw.githubusercontent.com/awslabs/cli-agent-orchestrator/main/src/cli_agent_orchestrator/services/fifo_reader.py
- https://raw.githubusercontent.com/awslabs/cli-agent-orchestrator/main/src/cli_agent_orchestrator/services/inbox_service.py
- https://raw.githubusercontent.com/awslabs/cli-agent-orchestrator/main/src/cli_agent_orchestrator/services/status_monitor.py
- https://raw.githubusercontent.com/awslabs/cli-agent-orchestrator/main/src/cli_agent_orchestrator/utils/orchestration.py
- https://raw.githubusercontent.com/farion1231/cc-switch/main/LICENSE
- https://raw.githubusercontent.com/farion1231/cc-switch/main/README.md
- https://raw.githubusercontent.com/farion1231/cc-switch/main/docs/user-manual/en/2-providers/2.1-add.md
- https://raw.githubusercontent.com/farion1231/cc-switch/main/docs/user-manual/en/2-providers/2.2-switch.md
- https://raw.githubusercontent.com/farion1231/cc-switch/main/docs/user-manual/en/2-providers/2.5-usage-query.md
- https://raw.githubusercontent.com/farion1231/cc-switch/main/docs/user-manual/en/3-extensions/3.4-sessions.md
- https://raw.githubusercontent.com/farion1231/cc-switch/main/docs/user-manual/en/4-proxy/4.1-service.md
- https://raw.githubusercontent.com/farion1231/cc-switch/main/docs/user-manual/en/4-proxy/4.2-routing.md
- https://raw.githubusercontent.com/farion1231/cc-switch/main/docs/user-manual/en/4-proxy/4.3-failover.md
- https://raw.githubusercontent.com/farion1231/cc-switch/main/docs/user-manual/en/4-proxy/4.4-usage.md
- https://raw.githubusercontent.com/farion1231/cc-switch/main/docs/user-manual/en/5-faq/5.2-questions.md
- https://raw.githubusercontent.com/farion1231/cc-switch/main/docs/user-manual/en/5-faq/5.3-deeplink.md
- https://raw.githubusercontent.com/farion1231/cc-switch/main/docs/user-manual/en/5-faq/5.4-env-conflict.md
- https://raw.githubusercontent.com/farion1231/cc-switch/main/docs/user-manual/zh/2-providers/2.1-add.md
- https://raw.githubusercontent.com/farion1231/cc-switch/main/docs/user-manual/zh/5-faq/5.2-questions.md
- https://raw.githubusercontent.com/gastownhall/gascity/main/docs/getting-started/coming-from-gastown.md
- https://raw.githubusercontent.com/gastownhall/gascity/main/docs/getting-started/dashboard.md
- https://raw.githubusercontent.com/gastownhall/gascity/main/docs/getting-started/faq.md
- https://raw.githubusercontent.com/gastownhall/gascity/main/docs/getting-started/how-gas-city-works.md
- https://raw.githubusercontent.com/gastownhall/gascity/main/docs/getting-started/quickstart.md
- https://raw.githubusercontent.com/gastownhall/gascity/main/docs/getting-started/troubleshooting.md
- https://raw.githubusercontent.com/gastownhall/gascity/main/docs/guides/configuring-an-agent.md
- https://raw.githubusercontent.com/gastownhall/gascity/main/docs/guides/connected-clients.md
- https://raw.githubusercontent.com/gastownhall/gascity/main/docs/guides/gastown-config-recipes.md
- https://raw.githubusercontent.com/gastownhall/gascity/main/docs/guides/harness-recipes.md
- https://raw.githubusercontent.com/gastownhall/gascity/main/docs/reference/cli.md
- https://raw.githubusercontent.com/gastownhall/gascity/main/docs/reference/config.md
- https://raw.githubusercontent.com/gastownhall/gascity/main/docs/reference/tmux-agent-slice.md
- https://raw.githubusercontent.com/gastownhall/gascity/main/docs/reference/trust-boundaries.md
- https://raw.githubusercontent.com/gastownhall/gascity/main/docs/runbooks/remote-hardened-city.md
- https://raw.githubusercontent.com/gastownhall/gascity/main/docs/tutorials/01-cities-and-rigs.md
- https://raw.githubusercontent.com/gastownhall/gascity/main/engdocs/architecture/api-control-plane.md
- https://raw.githubusercontent.com/gastownhall/gascity/main/engdocs/architecture/controller.md
- https://raw.githubusercontent.com/gastownhall/gascity/main/engdocs/architecture/formulas.md
- https://raw.githubusercontent.com/gastownhall/gascity/main/engdocs/architecture/glossary.md
- https://raw.githubusercontent.com/gastownhall/gascity/main/engdocs/architecture/health-patrol.md
- https://raw.githubusercontent.com/gastownhall/gascity/main/engdocs/architecture/index.md
- https://raw.githubusercontent.com/gastownhall/gascity/main/engdocs/architecture/messaging.md
- https://raw.githubusercontent.com/gastownhall/gascity/main/engdocs/architecture/session.md
- https://raw.githubusercontent.com/gastownhall/gastown/main/README.md
- https://raw.githubusercontent.com/giuliastro/harness-remote/main/README.md
- https://raw.githubusercontent.com/giuliastro/harness-remote/main/bridge/package.json
- https://raw.githubusercontent.com/giuliastro/harness-remote/main/bridge/src/acp-client.js
- https://raw.githubusercontent.com/giuliastro/harness-remote/main/bridge/src/acp-service.js
- https://raw.githubusercontent.com/giuliastro/harness-remote/main/bridge/src/config.js
- https://raw.githubusercontent.com/giuliastro/harness-remote/main/bridge/src/harness-profiles.js
- https://raw.githubusercontent.com/giuliastro/harness-remote/main/bridge/src/http-policy.js
- https://raw.githubusercontent.com/giuliastro/harness-remote/main/bridge/src/machine-daemon.js
- https://raw.githubusercontent.com/giuliastro/harness-remote/main/bridge/src/session-operation-ledger.js
- https://raw.githubusercontent.com/giuliastro/harness-remote/main/bridge/src/task-run-controller.js
- https://raw.githubusercontent.com/giuliastro/harness-remote/main/web/package.json
- https://raw.githubusercontent.com/kdlbs/kandev/main/LICENSE
- https://raw.githubusercontent.com/kdlbs/kandev/main/README.md
- https://raw.githubusercontent.com/kdlbs/kandev/main/docs/features.md
- https://raw.githubusercontent.com/manaflow-ai/cmux/main/docs/agent-hooks.md
- https://raw.githubusercontent.com/manaflow-ai/cmux/main/docs/feed.md
- https://raw.githubusercontent.com/mixpeek/amux/main/.claude/commands/amux.md
- https://raw.githubusercontent.com/mixpeek/amux/main/.claude/commands/orchestrate.md
- https://raw.githubusercontent.com/mixpeek/amux/main/amux
- https://raw.githubusercontent.com/mixpeek/amux/main/crates/amux-server/src/api/alerts.rs
- https://raw.githubusercontent.com/mixpeek/amux/main/crates/amux-server/src/api/session_verbs.rs
- https://raw.githubusercontent.com/mixpeek/amux/main/crates/amux-server/src/orchestrator/runtime.rs
- https://raw.githubusercontent.com/mixpeek/amux/main/crates/amux-server/src/push/mod.rs
- https://raw.githubusercontent.com/mixpeek/amux/main/crates/amux-server/src/runtime_jobs/autofix.rs
- https://raw.githubusercontent.com/mixpeek/amux/main/docs/rust-rebuild-plan.md
- https://raw.githubusercontent.com/mixpeek/amux/main/install.sh
- https://raw.githubusercontent.com/njbrake/agent-of-empires/main/LICENSE
- https://raw.githubusercontent.com/njbrake/agent-of-empires/main/README.md
- https://raw.githubusercontent.com/njbrake/agent-of-empires/main/docs/hooks/recovery.md
- https://raw.githubusercontent.com/njbrake/agent-of-empires/main/docs/push-notifications.md
- https://raw.githubusercontent.com/no-human-ai/no_human/main/CHANGELOG.md
- https://raw.githubusercontent.com/no-human-ai/no_human/main/LICENSE
- https://raw.githubusercontent.com/no-human-ai/no_human/main/README.md
- https://raw.githubusercontent.com/no-human-ai/no_human/main/TRADEMARK.md
- https://raw.githubusercontent.com/no-human-ai/no_human/main/docs/ARCH_REVIEW.md
- https://raw.githubusercontent.com/no-human-ai/no_human/main/docs/BACKENDS.md
- https://raw.githubusercontent.com/no-human-ai/no_human/main/docs/COST_LEVERS.md
- https://raw.githubusercontent.com/no-human-ai/no_human/main/docs/KNOWN_ISSUES.md
- https://raw.githubusercontent.com/no-human-ai/no_human/main/docs/NORTH_STAR_BENCH.md
- https://raw.githubusercontent.com/no-human-ai/no_human/main/docs/README.md
- https://raw.githubusercontent.com/no-human-ai/no_human/main/docs/blockers.md
- https://raw.githubusercontent.com/no-human-ai/no_human/main/docs/configuration.md
- https://raw.githubusercontent.com/no-human-ai/no_human/main/docs/eval.md
- https://raw.githubusercontent.com/no-human-ai/no_human/main/docs/security.md
- https://raw.githubusercontent.com/no-human-ai/no_human/main/docs/verification.md
- https://raw.githubusercontent.com/no-human-ai/no_human/main/src/no_human/agent/claude_backend.py
- https://raw.githubusercontent.com/no-human-ai/no_human/main/src/no_human/agent/supervisor.py
- https://raw.githubusercontent.com/no-human-ai/no_human/main/src/no_human/core/autonomy.py
- https://raw.githubusercontent.com/no-human-ai/no_human/main/src/no_human/core/bounds.py
- https://raw.githubusercontent.com/no-human-ai/no_human/main/src/no_human/core/health.py
- https://raw.githubusercontent.com/no-human-ai/no_human/main/src/no_human/core/infra_breaker.py
- https://raw.githubusercontent.com/omnigent-ai/omnigent-site/main/app/docs/build/harnesses/page.mdx
- https://raw.githubusercontent.com/omnigent-ai/omnigent-site/main/app/docs/use/builtin-agents/polly/page.mdx
- https://raw.githubusercontent.com/omnigent-ai/omnigent/main/LICENSE
- https://raw.githubusercontent.com/omnigent-ai/omnigent/main/README.md
- https://raw.githubusercontent.com/omnigent-ai/omnigent/main/deploy/README.md
- https://raw.githubusercontent.com/omnigent-ai/omnigent/main/docs/AGENT_YAML_SPEC.md
- https://raw.githubusercontent.com/omnigent-ai/omnigent/main/docs/POLICIES.md
- https://raw.githubusercontent.com/omnigent-ai/omnigent/main/docs/QUEUE_STEER_DESIGN.md
- https://raw.githubusercontent.com/omnigent-ai/omnigent/main/docs/harness-bench-design.md
- https://raw.githubusercontent.com/omnigent-ai/omnigent/main/examples/polly/agents/claude_code/config.yaml
- https://raw.githubusercontent.com/omnigent-ai/omnigent/main/examples/polly/config.yaml
- https://raw.githubusercontent.com/omnigent-ai/omnigent/main/examples/polly/skills/cross-review/SKILL.md
- https://raw.githubusercontent.com/omnigent-ai/omnigent/main/examples/polly/skills/fanout/SKILL.md
- https://raw.githubusercontent.com/omnigent-ai/omnigent/main/integrations/slack/README.md
- https://raw.githubusercontent.com/omnigent-ai/omnigent/main/omnigent/claude_native.py
- https://raw.githubusercontent.com/omnigent-ai/omnigent/main/omnigent/claude_native_bridge.py
- https://raw.githubusercontent.com/omnigent-ai/omnigent/main/omnigent/claude_native_forwarder.py
- https://raw.githubusercontent.com/omnigent-ai/omnigent/main/omnigent/claude_native_hook.py
- https://raw.githubusercontent.com/omnigent-ai/omnigent/main/omnigent/inner/terminal.py
- https://raw.githubusercontent.com/router-for-me/CLIProxyAPI/main/README.md
- https://raw.githubusercontent.com/slopus/happy/main/README.md
- https://raw.githubusercontent.com/slopus/happy/main/packages/happy-cli/README.md
- https://raw.githubusercontent.com/stablyai/orca/main/README.md
- https://raw.githubusercontent.com/stablyai/orca/main/cloud/README.md
- https://raw.githubusercontent.com/stablyai/orca/main/skill-guides/orca-cli.md
- https://raw.githubusercontent.com/stablyai/orca/main/skill-guides/orchestration.md
- https://raw.githubusercontent.com/stablyai/orca/main/src/main/agent-awake-service.ts
- https://raw.githubusercontent.com/superset-sh/superset/main/README.md
- https://raw.githubusercontent.com/superset-sh/superset/main/apps/docs/content/docs/agent-status.mdx
- https://raw.githubusercontent.com/superset-sh/superset/main/apps/docs/content/docs/automations.mdx
- https://raw.githubusercontent.com/superset-sh/superset/main/apps/docs/content/docs/mcp-server.mdx
- https://raw.githubusercontent.com/superset-sh/superset/main/apps/docs/content/docs/orchestration.mdx
- https://raw.githubusercontent.com/superset-sh/superset/main/apps/docs/content/docs/remote-access.mdx
- https://raw.githubusercontent.com/superset-sh/superset/main/apps/docs/content/docs/usage.mdx
- https://raw.githubusercontent.com/superset-sh/superset/main/apps/docs/content/docs/use-with-slack.mdx
- https://reviewcommit.substack.com/p/gas-town-a-review, https://tenzinwangdhen.com/posts/gastown-good-bad-ugly/, https://maggieappleton.com/gastown, https://pivot-to-ai.com/2026/01/22/steve-yegges-gas-town-vibe-coding-goes-crypto-scam/ (reviews/critiques — egress-blocked; claims taken from search snippets only)
- https://rywalker.com/research/oh-my-claudecode (egress-blocked; search snippet only: 'Independent benchmarks for these claims do not yet exist', 36.2K stars / 232 releases in five months)
- https://simonwillison.net/2026/Aug/4/steve-yegge/ and https://yegge.ai/essays/the-shape-of-things-to-come/ ('fell apart at the seams with Opus 4.7' / 'effectively burned down' — quoted via search snippets; both domains egress-blocked for direct fetch)
- https://sourceforge.net/projects/oh-my-claudecode.mirror/
- https://steve-yegge.medium.com/gas-town-from-clown-show-to-v1-0-c239d9a407ec (v1.0 post, PR/contributor figures — egress-blocked; figures via codex.danielvaughan.com and aviator.co snippets)
- https://steve-yegge.medium.com/welcome-to-gas-city-57f564bb3607 and https://yegge.ai/essays/welcome-to-gas-city/ (Gas City announcement, Apr 24 2026 — egress-blocked; content via search snippets and dsebastien.net summary)
- https://superset.sh/compare/agent-orchestrator-alternative and https://openalternative.co/blog/best-ai-coding-agent-orchestrators (competitor/aggregator pages, egress-blocked)
- https://thenewstack.io/anthropic-agent-sdk-confusion/ (egress-blocked; search snippet only)
- https://toolchew.com/en/review-multica-2026/ (egress-blocked; title/snippet only)
- https://umesh-malik.com/blog/claude-swap-multi-account-switcher-guide (egress-blocked)
- https://vibecodinghub.org/blog/agent-deck-review (egress-blocked)
- https://www.augmentcode.com/tools/open-source-agent-orchestrators (egress-blocked; quoted via WebSearch snippets: '90+ seconds waiting on tool approval', npm CLI frozen at 0.10.0)
- https://www.bitdoze.com/herdr-agent-multiplexer/ (egress-blocked; '#1 GitHub Trending 2026-06-30, ~15k stars at 105 days' via search snippet)
- https://www.digitalapplied.com/blog/anthropic-claude-credit-overhaul-june-15-2026 (search snippet: June 15 Agent-SDK credit change paused)
- https://www.metafilter.com/214064/Gas-Town-Burned-Down, https://vanja.io/yegge-agent-city-four-claims/ (Wheelhouse details — egress-blocked; via search snippets)
- https://www.star-history.com/slopus/happy/
- https://www.theregister.com/software/2026/02/20/anthropic-clarifies-ban-on-third-party-tool-access-to-claude/ (egress-blocked; Thariq Shihipar quote taken from search snippet)
- https://www.ycombinator.com/companies/herdr (egress-blocked; stats taken from search snippet)
- https://x.com/AWSOpen/status/1981025761084498406
- https://yeachan-heo.github.io/oh-my-claude-sisyphus-website/ (search snippet only)
- https://yetanotherorchestrator.app/apps/amux/ (search snippet: 291 stars, reviewed July 2026)
