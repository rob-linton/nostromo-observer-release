# NOSTROMO v3 — Migration Plan (commercial-grade)

**Status:** DRAFT for operator review · 2026-08-31 · **claims reviewed 2026-09-04** against primary sources — corrections are tagged **[corrected | added | qualified | clarified | status updated | dates verified 2026-09-04]** or as *Status / Evidence / Fact 2026-09-04* notes; evidence in [`RESEARCH.md`](../RESEARCH.md) (Part 5, Appendix D). Facts were corrected; the plan's decisions and scope were not changed by the review.

**Scope:** migrate the v2 pty-broker orchestrator onto Claude Code's native orchestration surfaces, add elastic worker scaling and a slot registry, rebuild the term as a product-grade cockpit, and harden every layer to commercial quality.

**Source research:** the 2026-08-31 four-lane market survey ("NOSTROMO vs the Field"), extended and re-verified by the 2026-09-04 comparison in [`RESEARCH.md`](../RESEARCH.md) (181 candidates surveyed, 22 deep-read and adversarially verified). Headline: the plumbing (pty scraping) is the worst available mechanism and has already been displaced as the default worker mechanism (Phase C headless default-on 2026-09-04 — "Phase C" is the headless-worker phase of the broker/term "Model A" work, `term/lib/main.dart:178`, not a phase of this plan's §6 ladder; pty workers remain the opt-out fallback until the §6 decommission); the brain (judgment loop), and the coupling of quota governance and audit/provenance discipline *to that supervisor*, remain unmatched **as a combination** — every individual component now exists somewhere in the field (§1, point 3) **[corrected 2026-09-04]**. That is the product.

## In plain English

Until 2026-09-04, every worker existed only because a terminal window held its pty open and the controller read workers by scraping screen bytes. Phase C (headless `-p` workers, default-on) has replaced the scraping, but a worker still lives only as long as the term process that spawned it, there is no daemon-managed session, and "which clone" is only partly machine-readable (`broker/src/slots.rs` holds cwd + label). v3 finishes the flip: workers become daemon-managed background Claude sessions that survive window closes; the controller reads and steers them through supported structured APIs; and the slot registry becomes the single source both the GUI and the controller consult **[status updated 2026-09-04]**. The broker shrinks into a small fleet daemon that owns slots, leases, spawning, usage, and audit. The term becomes a cockpit: the controller's live pane, a fleet/slot panel, and on-demand attach tabs. On top of that, this plan hardens everything — auth, packaging, onboarding, tests, docs — to the standard of a product a stranger could install and trust.

---

## 1. Why v3 (findings that force the move)

1. **Every read/write we do against a screen now has a structured, supported channel**: `claude agents --json` (lists every session, but carries `status`/`state`/`waitingFor` only for **background** ones — `state: blocked` + `waitingFor` is the needs-input signal; an interactive session appears with pid/cwd/kind/sessionId/name and no state field; the agent view TUI additionally shows Haiku one-line summaries — **[corrected 2026-09-04: probed on 2.1.260, which saw only a `done` session, so `blocked`/`waitingFor` are docs-verified, not probe-verified]**), cross-session `SendMessage` (an idle session wakes and takes a turn — our core unstick primitive as an API), blockable `Stop` hooks (and `TeammateIdle` where Agent Teams — experimental, §7 — are used), `agent_needs_input`/`agent_completed` notifications, `http` hooks, the Agent SDK, `claude attach` with catch-up recap. Screen-scrape ambiguity (phantom suggestions, ghost text, buffered-line provenance) evaporates with the mechanism. **Reliability caveat [added 2026-09-04]:** anthropics/claude-code #75037 (see §7 and §8, item 7) — a Phase 0 spike item before `--bg` carries workers.
2. **The v2 architecture has a hard scaling ceiling**: workers are GUI windows only a human can spawn; a dead term is an operator action. Elasticity is impossible by construction.
3. **Nobody ships our brain as a whole**: no product or OSS project provides the *combination* of semantic hang taxonomy + doctrine-driven adjudication + quota-aware fleet scheduling with account failover + injection-provenance discipline in one supervisor **[corrected 2026-09-04: every component exists somewhere — see the sub-bullets; RESEARCH.md §1.1, §2.5, Appendix D]**.
   - *Supervision at lower depth:* agent-deck (LLM conductor on a 15-min heartbeat; escalates design pickers by default), Gas Town Witness/Deacon (frozen since 2026-07-23), Gas City (30 s rules reconciler), amux (rules watchdog), repomon/repomind (refuses decision-class questions by design).
   - *Multi-account failover:* claude-swap (automatic, on the same OAuth usage endpoint `usage.rs` polls), Gas Town (`gt account` manual switch + `quota_dog` rotation), agent-deck and Orca (manual), teamclaude / claude-rotate / llmux (proxy-style).
   - *Provenance:* agent-deck detects prompt-suggestion ghost text from the SGR dim attribute; Claude Code's cross-session messaging treats a peer message as "never counts as your consent".
   - *Closest peers by layer:* agent-deck (whole-system model), Gas City (reconciler + Beads ledger), Omnigent (broadest mechanics: pty + SDK + server-side policy), herdr (pty substrate, 35k★), awslabs CAO and Untrivial AO (structured substrates), Paperclip / Multica (headless task boards), Paseo (SDK-based headless control plane), repomon (architecture), amux; Devin MultiDevin on the commercial side.
4. **The thin-orchestration middle is a graveyard** (Terragon shut 2026-02-09; Bloop shut 2026-04-10, Vibe Kanban's server features followed ~30 days later and the OSS project carries a 2026-04-24 sunset banner; Coder Tasks deprecated as of v2.34 (ESR from 2026-06-02) and disabled in v2.37 on 2026-09-01 — Coder describes the Tasks approach as having "basically scraped the stdout (and placed things in stdin)" of the wrapped harness and replaced it with Coder Agents running the loop in the control plane; Roo Code 2026-05-15; Continue.dev June 2026) **[dates verified 2026-09-04 against primary sources during the claims review; Roo Code and Continue.dev added]**. A commercial v3 must sell the supervisor layer and *ride* the native substrate, never compete with it.

## 2. Product thesis

**One sentence:** the autonomous supervisor that keeps your Claude Code fleet shipping while you sleep — quota-aware, audited, local-first.

- **Who it's for (initial):** individual power developers and small teams running multiple Claude Code sessions on their own machines against real repos — the exact population Anthropic's agent view serves with a *human* dashboard, upgraded with an AI supervisor, elastic scaling, and usage governance.
- **What is defensible:** (a) the judgment loop (/tick doctrine: hang taxonomy, picker adjudication, two-strike, attack-large-work); (b) quota-aware scheduling + multi-account awareness *coupled to the supervisor*¹; (c) the audit/provenance layer (every fleet mutation from one daemon, one log); (d) local-first + self-hosted *with a brain*².
  - ¹ **[corrected 2026-09-04]** Multi-account failover itself is shipped — claude-swap (automatic, 90% threshold with cooldown/hysteresis), Gas Town (`gt account` manual switch + `quota_dog` rotation), agent-deck and Orca (manual), proxy-style tools. Anthropic exposes per-session 5h/weekly `rate_limits` in the statusline JSON but has no multi-account support (feature request anthropics/claude-code#30031 open since 2026-03-02; later requests #44687 / #35856 were closed as duplicates of it). Unique: failover driven by, and feeding, a supervisor loop under Claude's own lock protocol.
  - ² **[corrected 2026-09-04]** Self-hosted execution is now common — Warp Oz, Cursor self-hosted cloud agents (2026-03-25), Anthropic self-hosted environments (public beta) and Managed Agents self-hosted sandboxes, Copilot on ARC runners — but all keep the control plane and inference with the vendor. The local-first open-source peers (Orca, herdr, Paseo, Harness Remote) are human-driven, and agent-deck's LLM conductor supervises only at lower depth (15-min heartbeat, idle treated as terminal, design pickers escalated). None couples supervision, quota governance and provenance in one brain.
- **What we explicitly do NOT build:** our own agent harness (ride Claude Code), cloud execution (local-first; Anthropic's cloud is the cloud story), a generic multi-agent framework.
- **Strategic risk, stated plainly:** Anthropic keeps absorbing this category from below. Mitigation is architectural: every release must be a thin, opinionated layer over native surfaces, so each Anthropic advance *reduces our maintenance* rather than obsoleting us. The parts they are least likely to ship (multi-account economics, opinionated doctrine, deep local dev-stack awareness — ports/DBs/services per slot) are our center of gravity.

## 3. Architecture: v2 → v3

| Component | v2 (today) | v3 | Disposition |
|---|---|---|---|
| `broker/` (nostromo-broker) | pty ring buffers, screen serializer, keystroke injection, guards, bus, audit, usage, layouts, MCP | **fleetd**: slot registry + leases, spawn/stop, usage + failover, audit, auth, policy, layouts; MCP + HTTP/WS; SQLite state | Shrinks & renames. Injection/screen machinery deleted; ~60% of crate survives |
| `term/` (nostromo-term) | hosts every worker pty; sidebar; injection plumbing | **Cockpit**: controller pane (real pty, kept), fleet/slot panel, attach tabs, command palette; NOSTROMO-LINK sidebar kept | Refocused. Worker pty *hosting* retired; xterm widget, window mgmt, layouts kept |
| Workers | `claude --dangerously-skip-permissions` inside term ptys | `claude --bg` daemon-managed background sessions, spawned into slot cwds with per-slot permission profiles | Replaced mechanism, same job |
| Controller | Claude session in a term pane, /tick over broker MCP | Same pane, /tick v3 over fleetd MCP + `claude agents --json` + SendMessage + hooks | Brain kept, levers swapped |
| `backend/` (observerd) | hook ingest + state inference + card UI | Ingest via native `http` hooks into fleetd; state *delivered* (needs-input/completed/failed), not inferred | Absorbed into fleetd; card UI (`app/`) retired |
| `bridge/` | password-gated remote viewer | Retired → native Remote Control + mobile app (has the provenance handling the bridge lacked) | Retired |
| Fleet console (`flagbridge/`) | none | A standalone console dialling each harness's console endpoint behind a `HarnessAdapter` (`BridgeAdapter` now, `FleetdAdapter` after Phase 1) — the durable half of remote access (identity, pairing, Mission, Fleet Inbox) that Remote Control cannot provide | New, durable |
| Bus | broker WS push bus + `[bus]` pty injection | Cross-session SendMessage (+ team task list/mailbox schema); fleetd relays fleet events | Replaced |
| Guards | role → inactive-controller → paused → user_active → ready | Policy in fleetd: reserved/pinned slots, operator-lease precedence, **attach guard** (explicit attach beats 60s typing heuristic), spawn budget gates | Upgraded |
| Provenance ladder | blake3 audit match vs screen text | Structural: message sender identity, origin stamping, one audited mutation path through fleetd | Mostly obsolete; audit log kept |

> **Status 2026-09-04:** Phase C (the headless-worker phase of the broker/term "Model A" work — see the header) shipped the *interim* worker mechanism ahead of this table — headless `claude -p --input-format stream-json --output-format stream-json` processes owned by the term, **default-on** (`OBSERVER_TERM_HEADLESS`, `term/lib/main.dart`), with the slot registry (`broker/src/slots.rs`), on-demand spawn (`broker/src/spawn.rs`), controller-model inheritance (`broker/src/model_relay.rs`) and `headless_state` categorization in `/tick`. The `--bg` daemon-session target in the Workers row above (and in the diagram below) is still ahead of the tree and gated on Phase 0 (#75037, §7). Workers bill to the Max subscription: `term/lib/src/env.dart` strips `ANTHROPIC_API_KEY` / `ANTHROPIC_AUTH_TOKEN` / `CLAUDE_CODE_OAUTH_TOKEN` from every pane (operator decision 2026-09-04: API billing is not planned for this fleet; the commercial enterprise API-key tier stays a §5.5 gate outcome).

**One diagram:**

```
                ┌──────────────────── fleetd ────────────────────┐
                │ slots · leases · spawn/stop · usage+failover   │
                │ policy (reserved/pinned/attach-guard) · audit  │
                │ SQLite · auth · MCP + HTTP/WS · hook ingest    │
                └──────▲───────────────▲────────────────▲────────┘
            MCP tools  │        HTTP/WS│                │ http hooks
     ┌─────────────────┴──┐   ┌────────┴─────────┐   workers: claude --bg
     │ Controller session │   │ Cockpit (term)   │   in slot cwds
     │ /tick v3 · governor│   │ fleet panel ·    │   read: claude agents --json
     │ autoscaler brain   │   │ attach tabs ·    │   steer: SendMessage
     └────────────────────┘   │ controller pane  │   attach: claude attach <id>
                              └──────────────────┘
```

**Retained pty path (deliberate, thin):** the controller pane, operator attach tabs, and any *non-Claude* interactive TUI a future fleet drives. This is the only screen-scraping left, and none of it is supervisory-critical.

## 4. Pillar detail

### 4.1 Slot registry + leasing

A **slot** is a provisioned working directory: full clone (or worktree — secondary choice, see below), its own gitignored `.env` set, ports, PG database, Redis lane — the current five-clones model made machine-readable.

```jsonc
{
  "slot": "sampleproject2",
  "path": "/home/reviewer/src/sampleproject2",
  "remote": "member8dc7eb7@example.invalid:ExampleOrg/sampleproject.git",
  "tags": ["sampleproject", "rust", "flutter"],
  "ports": { "api": 3002, "pg_db": "sampleproject2", "redis_db": 2 },
  "policy": "auto",            // auto | reserved (operator-only)
  "permission_profile": "standard",
  "lease": null                // { session_id, holder: "controller"|"operator", task, since }
}
```

Rules:

- **Generated, not hand-maintained.** A registry builder (extension of `setup.sh`/`dev-env-check.sh` logic) derives path/remote/ports from the actual `.env` files and `git remote`; only `tags`/`policy`/`profile` are human. The registry is validated against disk on every fleetd start and on demand — an independent oracle, never trusted prose.
- **Leasing is the single mutation path.** Controller autoscaler and cockpit GUI both lease through fleetd (atomic, audited). Operator leases outrank controller leases; `reserved` slots are invisible to the autoscaler.
- **Reconcile loop** (every tick): leases ⟷ ground truth (`claude agents --json` for `--bg` sessions; the broker's own pane/process table for pty panes and headless `-p` workers, which `agents --json` carries no state for) **[qualified 2026-09-04]**. Session gone → release. Unleased session found running in a slot → adopt-or-flag. Redo-don't-assume.
- **Multi-repo is first-class:** task → tag/repo requirement → free matching slot. Git-push-broadcast scope = slots sharing a `remote`.
- **Clones vs worktrees:** stays a per-slot storage choice, not an architectural one. Worktrees keep per-slot `.env` isolation (gitignored files are per-worktree) and add shared objects + instant ref visibility; clones stay fine. **No containers for sampleproject** (sampleproject `CLAUDE.md` §31 Docker ban) — full working dirs on bare metal remain the model.
- **Path discipline solved structurally:** every injected/spawned reference resolves against the slot's registered root — the absolute-path directive becomes mechanical.

### 4.2 Native-surface migration (mechanism swap)

| /tick concern | v2 lever | v3 lever |
|---|---|---|
| Read fleet state | read_screen × N panes | `claude agents --json` (`status`/`state`/`waitingFor` per **background** session — `state: blocked` + `waitingFor` = needs-input; interactive sessions are listed without a state field; Haiku summaries are TUI-only) **[corrected 2026-09-04]** |
| Detect blocked-on-input | screen heuristics | `agent_needs_input` notification hook + agent-view state |
| Unstick idle worker | send_input + send_control(enter) | SendMessage → idle session wakes and takes a turn |
| Answer a picker | inject digit keystroke | agent-view numbered-choice reply / SendMessage |
| Interrupt a runaway | send_control(C-c) | Esc/stop via agent view; `interrupt_session` for cloud |
| Context-full recovery | inject /compact | auto-compaction + SendMessage re-kick; per-agent restart in workflows |
| Killed-turn detection | frozen-token heuristics | `StopFailure` hook |
| Anti-idle teeth | 5-min tick sweep only | `Stop` blockable hook (+ `TeammateIdle` where Agent Teams are used — experimental, §7) + `asyncRewake` background hooks that wake Claude on exit 2 (documented; confirm on the pinned CLI, §8 item 9) — fire between ticks **[qualified 2026-09-04]** |
| Observability ingest | emit.sh → observerd | `http` hooks → fleetd ingest; OTel export optional |

The **/tick v3 skill** keeps its doctrine verbatim (DIRECTIVE #0/#1, categorization, two-strike, ≤2 reactivations, bias hints) and swaps only the levers. The hang taxonomy gets *simpler* — the entire phantom-buffer/ghost-text/wedged-term class disappears with the mechanism — and gains new entries (daemon-session failed state, hook-watchdog escalations).

### 4.3 Usage-governed min/max autoscaler

The elasticity feature, governed by the usage subsystem no peer couples to a supervisor (claude-swap and Gas Town rotate accounts; nobody schedules new work against remaining headroom) **[corrected 2026-09-04]**.

- **Pool model:** slots are the (slow-moving, operator-owned) capacity; agent sessions are the elastic part. `min` = pinned/warm sessions kept alive; `max` = hard cap.
- **Scale-up trigger:** task-queue depth (MASTER_PLAN-derived task list) AND all governors green:
  1. **Usage headroom** (`usage.rs`): projected burn vs 5h/weekly caps, per account; approaching cap → stop scaling, then park (NOSTROMO's own cap doctrine: park at cap, controller re-kicks after reset — Anthropic's native auto-continue at usage-limit reset is not offered for `--bg`/`-p` sessions, so the supervisor owns the resume **[clarified 2026-09-04]**).
  2. **Memory/CPU budget:** aggregate box RSS + load thresholds (the OOM doctrine as code — serialize/cap compiles, never spawn into a loaded box).
  3. **Slot availability:** free `auto` slot matching the task's tags.
- **Scale-down:** daemon reaps idle sessions (~1h native) + controller explicit stop below `min`; leases released on reap.
- **Rollout ladder (gate each step):** `manual` (GUI-only assignment) → `suggest` (controller proposes, operator confirms in cockpit) → `auto` (within min/max). Same discipline as the account-failover AUTO/MANUAL toggle.
- **Account failover interaction:** on failover, in-flight sessions continue on the credential swap at their next turn (v2-proven mechanics); the autoscaler re-computes headroom against the new account before any further scale-up.

### 4.4 Cockpit UX (the commercial face)

Three surfaces, one control plane:

1. **Controller pane** — unchanged interaction: a real pty, type to talk, sidebar, fatal-context watchdog, ultracode inject. The only load-bearing pty left.
2. **Fleet/slot panel** — the primary screen. Rows = slot → leased session → state → task → repo → ports. Data = fleetd (slots/leases/usage) ⋈ `claude agents --json`. Actions: **Assign** (slot + task → spawn), **Reserve/Release**, **Pin**, **Stop**, **Attach**, **Open terminal here**, **Open app** (slot's port map → one-click `http://localhost:<port>`), plus account/usage strip with failover state and the autoscaler mode toggle (manual/suggest/auto).
3. **Attach tabs** — click a session → embedded `claude attach <id>` in the slot cwd; catch-up recap; close tab, worker lives on. Attaching sets the **attach guard** in fleetd (controller holds off messaging that session) — explicit signal replacing the 60s typing heuristic.

Structured controller interaction, without a second command path: GUI buttons that require judgment ("Assign task…", "Re-plan", "Investigate slot 3") post a message into the controller's official inbox socket; buttons that don't (reserve, pin, open) act on fleetd directly. Day-one bootstrap: a tab embedding the stock `claude agents` TUI ships before any custom panel is finished.

## 5. Commercial hardening (all layers, same pass)

### 5.1 Security

- **No blanket `--dangerously-skip-permissions` in a shipped product.** Per-slot **permission profiles** (e.g. `safe` = default prompts routed to cockpit approvals; `standard` = curated allowlist via settings/hooks; `unrestricted` = today's behavior, explicit opt-in with a persistent badge on the slot row). Profiles are fleetd policy, stamped at spawn, shown in the UI, recorded in audit.
  - **Status 2026-09-04:** the Phase C headless spawn still hardcodes `--dangerously-skip-permissions` (`nostromo-headless/src/lib.rs:294`, `term/lib/src/headless_worker.dart:261`). Whether `settings.json` `permissions.deny` still binds under bypass is **UNVERIFIED**: `flagbridge/flagxo-home/README.md` infers it does not (from the absence of permission control-requests on the stream-json channel), but Anthropic's permission-modes doc states "Deny rules block in every mode, including `bypassPermissions`" (allow rules are what bypass ignores). Phase 0 must test it live — spawn a headless worker with `permissions.deny: ["Bash"]` and confirm whether Bash is removed or blocked — and the same inference in the flagxo README should be corrected once tested. Permission profiles remain plan; the intended interim boundary is OS-level confinement (the Flag Bridge plan's S8.5 `flagxo` unix login), which is itself not yet done — until then the headless workers run with no permission boundary at all (no deny list is configured for them), and the Flag XO's (the Flag Bridge plan's optional fleet-level AI tier, a headless Claude session) only boundary is the `flagbridge/flagxo-home/settings.json` deny list — enforced only if the Phase 0 test shows deny binds under bypass.
- **AuthN/AuthZ:** per-client tokens minted by fleetd (cockpit, controller, CLI, **and paired fleet consoles** each their own), OS keychain storage in release / in-memory in debug (the established keychain-by-build-mode doctrine), localhost by default. The **one sanctioned non-loopback listener per harness is the console endpoint**, bound to the WireGuard IP only (never `0.0.0.0`; mint refuses otherwise), serving pinned TLS with scoped, revocable, per-console credentials; per-pane attach for individual sessions may additionally use native Remote Control. (Amended per the NOSTROMO Flag Bridge plan §9.10 — the operator's current `MASTER_PLAN.md`, not in this tree — the broker stays loopback-only with its Host allowlist unchanged.)
- **Secrets:** account credentials (usage/failover) move from plaintext JSON to keychain-backed storage with an export-locked audit trail; failover swaps keep the v2 invariants (never refresh the active account; swap under Claude's own lock; tokens never serialize outward).
- **Audit:** every fleet mutation (lease, spawn, stop, policy change, failover, approval) through fleetd's single audited path; tamper-evident (hash-chained) log file; one-click export.
- **Supply chain:** `--locked` builds, pinned toolchain, signed releases, SBOM.

### 5.2 Reliability

- **fleetd as a supervised service** (launchd/systemd), crash-safe SQLite state (slots, leases, audit index, usage), versioned schema migrations, idempotent startup reconcile (ground truth = `claude agents --json` for `--bg` sessions, the broker pane/process table for pty and headless `-p` workers while they exist, + disk).
- **CLI-contract resilience:** the `claude` CLI is a fast-moving dependency. Ship a **contract-test suite** run in CI and at fleetd startup (probe `agents --json` schema, SendMessage semantics, hook events); on drift → degrade loudly to manual mode, never silently misread the fleet. Pin a tested CLI version range per release; feature-detect, don't assume.
- **Failure drills as tests:** kill fleetd mid-lease; kill the daemon's supervisor; revoke an account mid-run; fill the disk; each has a defined, tested recovery (the trust-the-box doctrine turned into chaos tests).

### 5.3 UX polish

- **First-run onboarding wizard:** detect `claude` CLI + auth state → scan chosen roots for repos → propose slots (auto-derived from `.env`s where present, guided creation where not) → pick permission profile → spawn first worker → guided first /tick. Target: **clean install → supervised fleet in under 10 minutes.**
- **States done properly:** empty (no slots yet), degraded (CLI contract drift → banner + manual mode), cap-parked (fleet asleep until reset — with countdown, not silence), conflict (operator lease vs autoscaler) — every state legible at a glance, no state that looks like another (the LOUD-vs-SILENT rule applied to UI).
- **Command palette** (⌘K): every fleet action keyboard-reachable; the existing shortcut map and window-layout presets carry over.
- **Notifications:** native desktop + mobile via Remote Control for needs-input/failed/cap-parked; the Slack integration is productized as **one fleet channel set** (`#nostromo-fleet-{inform,ask,plan}` + `#nostromo-bus`) with the **Fleet Inbox** — broker-owned questions, first-answer-wins across console/Slack/terminal, and a pinned always-current digest posted by the fleet console — **replacing** the per-login mirror/ask/plan triples (guided channel setup instead of doctrine-in-CLAUDE.md). (Amended per the NOSTROMO Flag Bridge plan §9.6.)
- **Theming:** professional default theme; the CRT/NOSTROMO-LINK skin ships as an option (it is a brand asset, not the default). Accessibility: semantic widgets throughout, full keyboard nav, reduced-motion respected (the sidebar timer-not-AnimationController rule already encodes this).

### 5.4 Quality engineering

- **Native `integration_test` suite** for the cockpit (established doctrine: finders + ValueKeys, per-file invocations), golden tests for panels, `flutter analyze` clean.
- **fleetd:** unit + integration tests incl. lease races, reconcile, governor math; the v2 fixture-replay idea reborn: a corpus of recorded `agents --json` snapshots + hook event streams replayed against /tick v3 (see Phase 2 gate).
- **Telemetry:** opt-in only, aggregate counts (fleet size, recovery categories), never code/prompt content; crash reporting with scrubbing.
- **Docs:** quickstart, operator guide (doctrine explained for strangers), admin/security page, troubleshooting mapped to the failure drills.

### 5.5 Packaging & licensing

- **Packaging:** signed+notarized macOS app (dmg) and Linux (deb/AppImage) for the cockpit; fleetd bundled and self-updating on a release channel; config migrations versioned.
- **BYO Claude account, always.** The product never proxies or resells model access (the Terragon lesson; also keeps us out of the harness business).
- **⚠ ToS/billing gate before any commercial launch (BLOCKING):** verify against primary sources (a) whether multi-account Max failover can ship in a paid product or must remain a personal/BYO configuration surfaced with warnings, (b) the SDK/headless auth posture (research indicates subscription auth is barred for SDK-built *products* and non-interactive use may draw from a separate credit pool — v3's `claude --bg` workers are Claude Code sessions, not SDK products, but this line must be confirmed in writing), (c) any constraints on driving the CLI programmatically at fleet scale. Outcome shapes the tiering: e.g. failover as a free "personal mode" feature vs. enterprise API-key mode.
  - **Evidence gathered 2026-09-04 (gate remains BLOCKING; RESEARCH.md Part 2 §2.7, Part 5):**
    - (a) failover: the Claude Code legal-and-compliance page states OAuth is "intended exclusively for purchasers of … subscription plans … to support ordinary use of Claude Code and other native Anthropic applications", that "Advertised usage limits for Pro and Max plans assume ordinary, individual usage", and that developers "may not collect, store, or intermediate Claude.ai credentials or session tokens" → the multi-account credential hot-swap is the exposed item; unresolved. (RESEARCH.md Part 4 recommends keeping the failover toggle MANUAL on these grounds even though the C4 swap test passed; that posture is decided at this gate, not here.)
    - (b) SDK/headless: the Agent SDK docs bar third parties from offering claude.ai login or rate limits; nothing "prevent[s] an end user from signing in to the unmodified Claude Code binary with their own Claude subscription"; the credit-pool question for background/non-interactive sessions stays open (§8 item 5).
    - (c) programmatic CLI at scale: issues #43556 and #56250, asking whether a subscriber automating the official CLI counts as a third-party harness, were closed "not planned" with no Anthropic reply; unresolved.
    - History: the section was added ~2026-02-18 (stricter wording) and softened 2026-04-04, when third-party harnesses moved to extra-usage billing.
  - **Fact 2026-09-04 (RESEARCH.md Part 3.3):** this fleet runs on Max-subscription auth — `term/lib/src/env.dart` strips `ANTHROPIC_API_KEY` / `ANTHROPIC_AUTH_TOKEN` / `CLAUDE_CODE_OAUTH_TOKEN` from every pane (pinned by `term/test/env_allowlist_test.dart`) and the operator has ruled out API billing for the fleet. Whether an enterprise API-key tier remains the commercial fallback is a gate outcome and is unchanged here.
- **Tiers (sketch, post-gate):** Free (cockpit + manual fleet, N≤2 slots) → Pro (supervisor loop, autoscaler, usage governor) → Team/Enterprise (multi-seat audit, policy packs, priority support).

## 6. Phases & exit gates

Each phase has an exit gate with an **independent oracle** (sampleproject `CLAUDE.md` §33 verification discipline). The current mechanism (Phase C headless `-p` workers, with v2 pty panes as the opt-out fallback) keeps running until Phase 2's gate passes — no capability gap, ever.

| Phase | Work | Exit gate (oracle) |
|---|---|---|
| **0. Premise validation** (~1–2 wk) | Spike every load-bearing native claim on THIS box + account: `agents --json` fields/stability (probed 2.1.260: `status`/`state` only for background sessions); background-session reliability (anthropics/claude-code #75037, open since 2026-07-06); SendMessage idle-wake latency; `claude --bg` with explicit slot cwd (auto-worktree disabled) loading the slot's `.env`/CLAUDE.md; `attach` UX; `agent_needs_input`/`StopFailure`/`http` hooks firing; whether `--bg` sessions draw from the Max pool; `permissions.deny` under `--dangerously-skip-permissions` on a headless worker (§5.1); `asyncRewake` honoured with a captured payload (§8 item 9); ToS questions drafted | A demo: 1 controller + 2 native background workers complete real sampleproject tasks for a full day, zero ptys, zero screen reads — verified from git results + fleetd audit, not from session claims |
| **1. fleetd** (~2–3 wk) | Refactor broker → fleetd: promote the shipped slot registry (`slots.rs`) + spawn/stop (`spawn.rs`) into fleetd, add the registry builder, leases, policy, audit index, SQLite, auth; keep usage.rs; tri-mode (pty panes, headless `-p` workers and `--bg` sessions coexist) | Registry survives kill -9 + restart with zero lease drift vs `agents --json` for `--bg` sessions AND vs the broker's own pane/process table for pty panes and headless `-p` workers (chaos test); registry builder output byte-validated against every slot's live `.env` |
| **2. /tick v3** (~2–3 wk) | Port the tick skill to native levers; build the snapshot/event fixture corpus; parallel-run | **Both-halves parity gate:** on a recorded week of fleet activity, v3 detects ≥ every hang/needs-input the current /tick (pty tells + `headless_state`) detected (deny: no missed hang) AND takes no action on healthy sessions (preserve: no false nudges); then a live week where v3 supervises and v2 only observes, with zero operator-rescued misses |
| **3. Cockpit** (~3–4 wk) | Fleet/slot panel, attach tabs + attach guard, command palette, inbox-socket buttons; retire worker pty hosting (already non-default since Phase C); embedded `claude agents` tab ships first | Operator runs a normal work week entirely from the cockpit — assign, steer, attach, hand-back — without touching raw CLI for fleet ops; integration_test suite green |
| **4. Autoscaler** (~2 wk) | Governor (usage+memory+queue), min/max, manual→suggest→auto ladder | 48h in `auto` with induced load swings: zero cap overruns, zero OOM-risk spawns (governor logs vs actual box metrics as oracle), correct park-and-resume across a real cap reset |
| **5. Commercial hardening** (~4–6 wk) | Permission profiles, keychain secrets, contract tests, failure drills, onboarding wizard, states/palette/theming, packaging+signing, docs; ToS gate resolved | A stranger (not reviewer) goes clean-machine → supervised fleet on their own repo in <10 min using only the docs; all failure drills green; security review of fleetd surface passes |
| **6. Beta → GA** (~4+ wk) | 5–10 external beta users, telemetry-informed fixes, pricing/licensing wiring, support channel | Beta users run ≥2 weeks unaided; crash-free sessions >99%; GA checklist (docs/site/update channel/licensing) complete |

**Decommission order (only after Phase 2 gate):** worker pty hosting (already non-default) → observerd inference (keep ingest) → bridge **(only after the console endpoint in `console-auth` is served by fleetd)** → screen-based provenance ladder. `app/` card UI retires at Phase 3. The `/tick` doctrine, Slack loop, MASTER_PLAN discipline, and audit culture are never decommissioned — they are the product. (Bridge-retirement gate amended per the NOSTROMO Flag Bridge plan §9.10: the bridge cannot be retired before a console endpoint replaces its remote-access role.)

## 7. Risk register

| Risk | Likelihood | Mitigation |
|---|---|---|
| Anthropic ships a native supervisor loop | Medium | Stay a thin layer over native surfaces; concentrate on what they won't ship (multi-account economics, local dev-stack awareness, opinionated doctrine, cross-repo slots); speed to beta |
| Experimental APIs churn (agent teams, agent view are preview) | High | Contract tests + version pinning + loud degrade to manual; prefer documented surfaces (SendMessage, hooks; `--bg` once the #75037 reliability spike passes — see the "Background sessions not reliability-grade" row below and §8 item 7) over experimental ones (teams optional, not load-bearing) |
| ToS blocks multi-account failover in a paid product | Medium | §5.5 blocking gate before launch; fallback = personal-mode feature + enterprise API-key tier |
| Native levers miss a hang class v2 caught on screens | Medium | Phase 2 both-halves parity gate against recorded real activity; keep the thin pty attach path as a manual escape hatch |
| Billing: `--bg` sessions drawing from a different pool than interactive | Low-Med | Phase 0 empirical check on a real account before any architecture bet |
| Background sessions not reliability-grade for unattended fleets (#75037: stop ~10 min after last activity, crash-loop on attach) | Medium | Phase 0 reproduces on this box + pinned CLI; keep the Phase C headless `-p` path (already default-on) as the worker mechanism until `--bg` is proven; the v2 pty path stays as the opt-out fallback |
| Single-operator product assumptions leak into a multi-user product | Medium | fleetd auth/audit designed per-client from Phase 1; multi-seat deferred but not precluded |

## 8. Open verification items (secondary-source claims — confirm against primary docs/tests before the dependent phase)

1. `claude agents --json` exact schema + stability guarantees (Phase 0). Fields partly probed on 2.1.260 (§1, point 1); schema stability still open.
2. SendMessage idle-wake semantics + throttling limits at fleet scale (Phase 0).
3. `--bg` auto-worktree opt-out + cwd/env inheritance (Phase 0 — load-bearing for slots).
4. Hook events (`agent_needs_input`, `StopFailure`, `TeammateIdle`, `asyncRewake` — documented, see item 9, `http` type) — presence and payloads on the pinned CLI version (Phase 0).
5. Subscription vs credit-pool billing for background/non-interactive sessions (Phase 0).
6. ToS posture on multi-account failover + programmatic CLI orchestration in a commercial product (Phase 5 gate, drafted Phase 0). Partially resolved 2026-09-04 — see §5.5; the automation-vs-harness line remains unanswered by Anthropic.
7. anthropics/claude-code #75037 — background sessions stopping ~10 min after the last interaction / crash-loop on attach (Phase 0; load-bearing for `--bg` workers). **[added 2026-09-04]**
8. Whether the persisted `effortLevel` setting / `CLAUDE_CODE_EFFORT_LEVEL` accept `ultracode` — per the model-config docs they do **not**; the documented persistent route is `"ultracode": true` in a settings file or via `--settings`. The `--effort ultracode` launch flag is confirmed accepted since Claude Code 2.1.203 (probed on 2.1.260: `--effort bogus` warns, `--effort ultracode` does not). Phase 0/1 check: confirm on the pinned CLI whether a session launched with `--effort ultracode` (or `"ultracode": true` via `--settings`) reports ultracode on turn 1. If it does, the term's `/effort ultracode` first-turn inject (§4.4 item 1) becomes redundant — whether to drop it is a §4.4 decision for the operator, not made here. **[added 2026-09-04]**
9. `asyncRewake` (named in item 4) is not covered by the 2026-09-04 research but IS documented in the hooks reference as a command-hook field (`asyncRewake: true` runs the hook in the background and wakes Claude on exit code 2, surfacing stderr/stdout as a system reminder). Phase 0: confirm the field is honoured on the pinned CLI and capture a real payload. **[added 2026-09-04]**
