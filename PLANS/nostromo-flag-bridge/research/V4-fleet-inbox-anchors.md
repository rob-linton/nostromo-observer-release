# V4 — Fleet Inbox / channels / H16–H20 anchor pass (S0.9)

Date: 2026-09-04 · Lane: w1 · Clone: `/home/reviewer/src/cso-w1` · Base: `main` @ `source-revision-0273`
Scope: MASTER_PLAN §9.6 (Mission pipeline), §9.6.1 (Fleet Inbox), §9.6.2 (fleet channels)
and the harness-side additions **H16–H20** (§9.4.2).

**Method (a "V1-style anchor pass"):** every source-file/line anchor cited by these
sections was ground-truthed against the live worker tree with `grep -n` / `sed -n`,
exactly as §9.11 corrected the pre-build record. Each row records the plan's cited
coordinate, the **live** coordinate, and a status:

- **CONFIRMED** — the cited fact holds (line drift of ±1–3 is normal on a moving tree; the live coord is authoritative).
- **CORRECTED** — the fact is real but the cited coordinate points elsewhere; the live coordinate is given so no one builds against the wrong seam.
- **PLANNED-NEW** — the anchor names a file/route/method that is *to be created* by a later step (not present yet, by design).
- **MISSING** — the anchor names an existing-looking artifact that is absent from the tree (a real gap to create; never a silent "assume it exists").

**Result: 0 REFUTED.** No cited *existing-code fact* is false. Every discrepancy is
either line drift, a coordinate redirect (ArcSwap), or a to-be-created file — none of
which is a refutation of a plan claim.

---

## §9.6 — Mission summary pipeline

| Cited anchor | Live coordinate | Status | Note |
|---|---|---|---|
| `/tick` Step 8 produces `harness-summary.json` | `.claude/commands/tick.md` has Step 8 (writer added by S2.4) | CONFIRMED | Step 8 exists; the summary-writer body is S2.4. |
| `tick.md:580-582` hashes MASTER_PLAN | `tick.md:583` — `master_plan_sha = first 12 hex of b3sum/shasum of MASTER_PLAN.md, computed fresh that tick` | CONFIRMED | ±1 line drift; the hash mechanism is present. |
| `state.rs:42-45` — the `ArcSwap<Value>` pattern for `set_harness_summary` (H5) | **CORRECTED → `registry.rs:207`** (`pub topic: ArcSwap<String>`; `use arc_swap::{ArcSwap, ArcSwapOption}` at `registry.rs:8`; `ArcSwap::from_pointee` at `registry.rs:270`). `state.rs:42-45` is the `usage: UsageStore` field (a lock-free arc-swap store, **not** a literal `ArcSwap<Value>`). | CORRECTED | H5/S2.3 should model `set_harness_summary`'s `ArcSwap<Value>` on `registry.rs:207` (or `UsageStore`), **not** `state.rs:42-45`. |
| `set_pane_topic` at `broker/src/mcp.rs:517-529` (model for `set_harness_summary`) | `mcp.rs:520` (`async fn set_pane_topic`; `SetTopicArgs` at `mcp.rs:94`) | CONFIRMED | ±3 line drift. |
| `coordination-hints.json` atomic `.tmp`+rename discipline | referenced pattern; used across the orchestrator | CONFIRMED | Doctrine, not a code line. |

## §9.6.1 — Fleet Inbox

| Cited anchor | Live coordinate | Status | Note |
|---|---|---|---|
| keystroke oracle: `user_active_until_ms`, `last_term_to_server_at_ms` | `registry.rs:175` (`user_active_until_ms`), `registry.rs:184` (`last_term_to_server_at_ms`); also `last_activity_at_ms` at `registry.rs:177` | CONFIRMED | The terminal-answer oracle fields all exist. |
| the 300 ms post-bus auto-Enter (dormant-buffer hazard) | `bus.rs:405` (`fn schedule_enter_flush`), const `BUS_ENTER_FLUSH_DELAY_MS = 300` at `bus.rs:69`, call sites `bus.rs:386` / `:493` | CONFIRMED | The auto-Enter the wake-nudge must avoid is real and located. |
| `[inbox]` joins the provenance-ladder closed tag set (S0) | `CLAUDE.md` rung D closed set now includes `[inbox]` | CONFIRMED | Landed in S0.8 (PR #194). |
| `tick.md 0.5.C` — the ask post that `ask_operator` replaces | `tick.md:143` (`### 0.5.C — … OUTBOUND — post questions`) | CONFIRMED | |
| `reports/orchestrator/slack-open-questions.json` (becomes broker-written mirror) | referenced in `tick.md` 0.5.D | CONFIRMED | |
| broker question store / `ask_operator` / `poll_answers` / MCP tools / `GET /questions` | — | PLANNED-NEW | H16 / S2.8 (`broker/src/questions.rs`, new MCP tools + routes) — not present yet, by design. |

## §9.6.2 — One fleet channel set

| Cited anchor | Live coordinate | Status | Note |
|---|---|---|---|
| `tick.md 0.5.0` (channel resolve + degradation) | `tick.md:93` (`### 0.5.0`) | CONFIRMED | |
| `bin/slack-corpus-merge.py` (fed from `GET /slack/raw`) | present + tracked | CONFIRMED | The `GET /slack/raw` broker endpoint is PLANNED-NEW (H16/S2.8). |
| `GET /slack/raw` broker endpoint | — | PLANNED-NEW | Added by H16/S2.8. |
| `/blockers`, `/nostromo-reset`, `/super-tick`, `/new-master-plan` (updated by H19) | `.claude/commands/{blockers,nostromo-reset,super-tick,new-master-plan}.md` all present | CONFIRMED | |
| `NOSTROMO_FLEET_CHANNELS` / `NOSTROMO_INFORM_MIRROR` switches | — | PLANNED-NEW | Added by H14 (`setup.sh`) / H19. |

## H16–H20 (harness-side additions)

| Row | Cited target(s) | Status | Note |
|---|---|---|---|
| **H16** broker question inbox | `broker/src/questions.rs` (NEW), `mcp.rs`, `routes.rs` | PLANNED-NEW | S2.8. `broker/SLACK.md` exists; `nostromo-slack/` **now exists** (w2 landed S2.9). |
| H16 `slack.rs` new methods (`post_message(thread_ts)`, `update_message`, `replies`, `pin`/`unpin`/`pins_list`, `users_lookup`) | current `broker/src/slack.rs` has `post_message(channel,text)` + `history(...)` (+ S0.6 `classify_author`/`is_operator`, S0.7 injectable base) | PLANNED-NEW | The extra methods are added when `slack.rs` is extracted into `nostromo-slack` (S2.9, w2). The **fake-slack server (S0.7) already serves** `chat.update`, `conversations.replies`, `pins.*`, `users.lookupByEmail` so those methods are testable on arrival. |
| **H17** bridge questions | `bridge/src/main.rs`, `bridge/src/fanout.rs` | CONFIRMED (files exist) | Question proxy/envelope is S4.5. |
| **H18** console QUESTIONS + digest | `flagbridge/` | CONFIRMED (crate exists — w4 landed S5.1/S5.2) | Screens/digest are S5. |
| **H19** skills/docs/scripts | `tick.md`, `super-tick.md`, `blockers.md`, `nostromo-reset.md`, `new-master-plan.md`, `nostromo-bus.md`, `broker/SLACK.md`, `SECURITY.md`, `QUICKSTART.md`, `setting-up-linux/README.md`, `box-kit/` — **all present** | CONFIRMED | See two exceptions below. |
| H19 `bin/check-slack-mirror-fresh.sh` (mode-aware) | **absent from the tree** | MISSING | Matches §9.11 "untracked"; to be created in S2.10. Not a refutation — a to-create gap. |
| H19 `bin/check-flag-console-alive.sh` (NEW) | absent | PLANNED-NEW | Created by S2/S5 (console watchdog). |
| H19 `PLANS/nostromo-v3-migration-plan.md:134,150` (amended by S0.2) | `:134` = "…localhost by default; remote access only via native Remote Control — we ship no listener on 0.0.0.0."; `:150` = the Notifications / "Slack mirror/ask/plan loop" bullet | CONFIRMED | S0.2 amends these + `:38` (component row) and `:181` (decommission order). |
| **H20** channel migration | operator + S7 runbook | CONFIRMED (no code anchor) | S7. |

## v3 migration-plan anchors (cited by §9.10 / H19; S0.2 target)

| Cited | Live | Status |
|---|---|---|
| `:38` component-table bridge row | `bridge/ \| password-gated remote viewer \| Retired → native Remote Control … \| Retired` | CONFIRMED |
| `:134` "no listener on 0.0.0.0" | present verbatim | CONFIRMED |
| `:150` Notifications / Slack loop bullet | present | CONFIRMED |
| `:181` decommission order (`… bridge → screen-based provenance ladder`) | present | CONFIRMED |

---

## Summary

- **CONFIRMED:** the Mission-pipeline seams (tick Step 8 + hash, `set_pane_topic` model, roster fields), the Fleet-Inbox oracle fields + the 300 ms auto-Enter hazard, `[inbox]` in the closed tag set, every H19 skill/doc target, all four v3-plan lines.
- **CORRECTED (1):** the `ArcSwap<Value>` pattern for `set_harness_summary` (H5) is at **`registry.rs:207`**, not `state.rs:42-45`. Recorded here so S2.3 builds against the real seam.
- **PLANNED-NEW:** the broker question store + tools + `GET /slack/raw` + fleet-channel switches + the extra `slack.rs`/`nostromo-slack` methods (S2.8/S2.9/S2.10) — all to-be-created, as designed.
- **MISSING (1):** `bin/check-slack-mirror-fresh.sh` (to create in S2.10; matches §9.11).
- **REFUTED: 0.**
