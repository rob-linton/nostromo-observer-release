# Fleet Inbox question tool — next-gen design (research)

**Status:** RESEARCH / DESIGN — no code. This is the iteration *beyond* the v1 that **shipped** — the console half in **#308**
(rich QUESTIONS UX: context paragraph + preferred-first multiple choice + "something else"
free-text) and the broker-producer half in **#317** (`context` + per-option `recommended`),
both landed *after* this doc (#306). Build on v1; do not duplicate it.
**Author lane:** w3 (research assignment). **Date:** 2026-09-06.
**Grounded against `main`:** `flagbridge/src/inbox.rs`, `flagbridge/viewer/assets/questions.mjs`,
`broker/src/questions.rs` (all tracked). Cross-referenced to the **operator-local, gitignored**
MASTER_PLAN §9.6.1 (Fleet Inbox) / §9.7 (QUESTIONS screen) — *not on `main`*; the code-level
facts attributed to §9.6.1 (≤20 open/ship, ≤6 asks/10 min, secret-shape redaction, keystroke
oracle) are all present in `broker/src/questions.rs`.
**Constraints honoured:** wire values `controller`/`worker` frozen; schema evolves
**additively** (serde-defaulted, forward/backward compatible — the pattern `inbox.rs`
already uses); the broker owns the question object, the console only renders; the fleet
**never blocks** on an unanswered question. No secrets.

> **SHIPPED SINCE THIS DOC (#306), reconciled against `main` 2026-09-07 — a live working doc.**
> v1 is **shipped, not in flight**: console rich QUESTIONS UX (#308) + broker producer (#317).
> On `nostromo.question/1` (the constant is unchanged — **no `/2` was cut**; the rich fields
> landed additively) the object now carries `context`, a per-option `recommended: bool`, and
> `effect` with `#[serde(alias="description")]`; `ask_operator` gained `context?` + `options_json?`.
> Also already shipped: the **author-kind answer-provenance gate** (`broker/src/inbox.rs`: a bot
> reply becomes a flag-candidate, an allowlisted operator's first reply wins, a non-allowlisted
> human is ignored — §7.5); a base scrollable cross-ship card inbox (`#qlist`), a bulk `ANSWER ALL`,
> the OP-15 "cannot-see ≠ nothing-pending" digest guarantee (#348/#365), and a pre-mint HELD
> re-attempt spool (#422). **Still future (this doc's real remaining scope):** `confidence{}` +
> `consider_opposite`; inline previews; the tabular provenance-column inbox + keyboard triage;
> a staged outbox/undo/grouping batch UI (a `QuestionsScreen`/`prepareSend` model exists in
> `questions.mjs` but is unwired); decision history/audit; threading; and the escalation ladder
> + reachable `expired`/`UNHANDLED` (the `Status::Expired` variant is declared but never set,
> and `prune()`+`RETENTION_MS` exist but have no runtime caller). Phase markers below are
> updated to this boundary.

---

## §0 · Thesis

Answering questions is a NOSTROMO captain's core task, and at 8–10 ships it is the
scarcest resource in the loop. Our current question is a **one-liner + a cryptic
multiple choice where "option 1 is usually right, but not always."** That single
sentence names two distinct failures the research pins down precisely:

1. **Under-informed** — the question doesn't carry enough to decide well or fast
   (no rich per-option tradeoff, no preview of what would change, no *why*-recommended,
   no confidence).
2. **Biased** — putting the recommended option **first** and marking it "recommended"
   stacks **primacy + authority + default** bias, so a wrong option 1 gets picked for
   three non-content reasons at once (NN/g primacy; GOV.UK radios; default-effect
   research). Add AI **anchoring** and **automation bias** and the human rubber-stamps
   the machine exactly when it is wrong.

The next-gen tool is therefore **two things at once**: a *decision-support* surface
(rich context, calibrated confidence, previews, audit) **and** a *bias-resistant*
one (separate "recommended" from "first/default", track prominence to confidence,
give real escape hatches). It is also a **fleet** tool: a scrollable, provenance-rich,
keyboard-fast **multi-ship inbox** with batch answering — none of which a single-session
modal like AskUserQuestion can do.

---

## §1 · Where we are (the v1 baseline, and the gap)

**Today's object** (`nostromo.question/1`, broker-owned, `~/.observer-term/questions.json`;
verified in `broker/src/questions.rs` + mirrored in `flagbridge/src/inbox.rs`):

```
{ id "<CALLSIGN>-q<n>", instance_id, callsign, severity: high|routine,
  question (plain English ≤4 KB), context (plain English, text-only),   // context: SHIPPED #317
  options: [{key 1-9, label, effect|description, recommended?}],        // recommended bool: SHIPPED #317
  asked_at, seq, status: open|answered|acked|withdrawn|expired,         // NB: `expired` declared but never set yet
  answer: {text ≤2 KB, option_key?, by: console:<label>|slack:<user>|terminal|flag:<bot>, at},
  ack_at, slack_ts, ack_slack_ts, flag_candidates: [{bot_id, text, ts}] }
```

**v1 — SHIPPED (#308 console + #317 broker) — the baseline this doc extends, NOT re-does:**
- a plain-English **context paragraph** (beyond the one-liner `question`),
- a **preferred-first** multiple choice,
- a **"something else"** free-text escape.

`questions.mjs` already gives us: severity-then-age sort, per-card render model, the
`⚑ N` open badge + per-ship counts, `needsConfirm` on `high`/`GO`, and the live
`POST /api/questions/:id/answer` write path (control scope; the bridge stamps `by`).
§9.6.1 already gives us the load-bearing **fleet mechanics**: broker-owned object,
1-second fan-out, three answering surfaces (console / Slack / terminal) with
**first-answer-to-the-broker-wins**, the keystroke oracle, the wake nudge, and the
pinned Slack digest.

**The gap (what v1 still lacks — this doc's scope).** Per-option **descriptions** already
ship (`effect`/`description` alias), a base **scrollable cross-ship card inbox** already ships
(`#qlist`, severity-then-age), and a bulk **ANSWER ALL** primitive already ships (#308) — so
the remaining gap is: **inline previews**; a machine-readable *why-recommended* + *confidence*;
the **tabular provenance-column** inbox layout + grouped-fan-out rows + **keyboard-fast** triage
(no inbox keymap exists yet); a **staged outbox / undo / grouping** batch UI (a
`QuestionsScreen`/`prepareSend` model already exists in `questions.mjs` but is **unwired** into
the DOM); a decision **history/audit** view; follow-up **threading**; and an explicit
**never-block + safe-default** escalation model (the OP-15 "cannot-see vs nothing-pending" half
already ships, #348/#365). Cutting across all of it, **bias resistance** so the fast path
doesn't become a wrong-answer funnel.

---

## §2 · AskUserQuestion — what to keep, and its structural limits

AskUserQuestion is the right micro-UX and the wrong macro-architecture. Keep its
primitives; reject its shape.

**Keep (battle-tested primitives; v1 already mirrors most):**
- **`header` chip (≤~12 chars) + full question + 2–4 typed options.** Each option is a
  `{label, description}` pair — **label = scannable (1–5 words), description = the
  actual tradeoff (1–2 sentences).** This split is the single most transferable idea:
  our `options[].effect` should become a real `label`/`description` discipline.
  (Agent SDK, *Handle approvals and user input*.)
- **Always-on "Other" free-text**, returned as the raw typed value (never the literal
  "Other"), plus a card-level freeform "reply generally". (Keep v1's "something else";
  add both granularities.)
- **Per-option `preview`** (`previewFormat: "markdown"` ASCII/code, or sanitised
  `"html"`) attached only where a visual comparison helps. This is the direct ancestor
  of our inline previews.
- **`multiSelect`** for genuinely multi-pick single questions.
- **`defer` + out-of-band notify** (`canUseTool` can stay pending; a `PreToolUse`
  `defer` lets the process exit and resume; a `PermissionRequest` hook fires external
  notifications). This is the closest upstream analogue to our async model — adopt it
  as the concurrency stance (§8).

**Structural limits (why a fleet tool must exist):**
| Limit | Consequence for a fleet |
|---|---|
| **Single blocking modal, one session** — halts that turn until answered | A ship raising a question would stall its own loop; there is no fleet-wide queue. |
| **~60 s interactive timeout** → "just pick recommended" | Hostile to a human pacing 8–10 ships; guidance literally says accept option 1 to proceed — the exact anti-pattern. |
| **Ephemeral, no persistent queue, no audit trail** | Answers vanish into context; no "who answered what, when", no re-open. Our persisted `answer{}` + history is the core differentiator. |
| **No cross-session provenance; not callable from subagents** | No callsign / originating run; delegated work can't ask. Our broker-mediated inbox accepts from any layer. |
| **No confidence, no why-recommended, no threading** | The four features we add. |
| **No author identity or authorization** — any input in the session IS "the answer" | It cannot tell an authorized operator from a delegated agent, a bot, or a stray paste. Our broker classifies every reply by `author_kind`/`is_operator` and *quarantines* a bot's message as a flag-candidate rather than executing it (§7.5). |
| **Bundle capped at 4 questions; answers keyed by question *text*** | We need arbitrarily many across ships, keyed by stable `id`/`option_key` (do **not** regress to text keys — collides on duplicate questions). |

**Net:** keep the option-card micro-UX; replace the modal with a persistent,
non-blocking, provenance-rich, auditable multi-ship queue.

---

## §3 · What a fleet question tool needs beyond a single-session modal

Mapping the operator's checklist to the research, each item made concrete:

1. **Scrollable MULTI-question inbox** across ships — severity-then-age sorted,
   colour-coded, one screen for 8–10 ships (PagerDuty urgency-pinning; Opsgenie
   source/dedup columns; GitHub notifications "awaiting-you" filter).
2. **Per-question plain-English context** — already a v1 field; keep it ≤4 KB, rendered
   as text never HTML (§9.6.1 anti-hostile-ship rule).
3. **Answer-together batching** — mark N, answer, **SEND once** (Gmail `x`+`e`,
   Superhuman staged drafts, PagerDuty bulk actions). Batch is *staged*, not naive
   select-all (§6.4).
4. **Provenance** — which **ship/XO** asked · **severity** · **age** · raised-N× on
   every row, hotkey-through to that ship's context (Opsgenie/PagerDuty columns).
5. **Decision history / audit trail** — an append-only, queryable record
   {decision, chosen option, actor, surface, timestamp, reason}; never deleted; a
   recallable answered-history view (ServiceNow/Jira; GitHub `is:done`).
6. **Why-recommended + confidence** — a machine-readable rationale + a **plain-language,
   evidence-grounded** confidence band (Renovate Merge Confidence; NN/g "display AI
   confidence in words, not %").
7. **Follow-up threading** — an answer can spawn a clarifying question, threaded and
   anchored to its parent (Shape of AI *follow-up*; ClarifyAgent info-gain gate).
8. **Inline previews** — diff / table / mockup rendered *in the card*; the preview **is**
   the review surface (Copilot Edits per-hunk accept; Slack Block Kit inline).
9. **Keyboard-fast answering** — `j/k`, `o`, `1–9`, letter-verbs, `/` filter, `Cmd-K`
   palette, stage→`S` send (Superhuman/Gmail/Linear/k9s).
10. **Safe defaults** — but "safe default" ≠ auto-deciding the human's answer. Every
    incident tool escalates *notification* on no-response and **never auto-resolves**
    the decision; the only path that keeps a ship moving is the XO's **own explicit,
    reversible, auditable default** while the question stays open (§8).
11. **Never blocking the fleet** — the question is a deferred, queued object; the ship
    keeps working; the console/Slack/terminal reconcile asynchronously (already the
    §9.6.1 model — this doc hardens it with snooze-timers and escalation).

---

## §4 · Cross-cutting principles distilled from peer patterns

Six research streams (incident on-call, approval queues, choice architecture,
keyboard triage, AI-provenance, AskUserQuestion) converge on **seven principles**:

- **P1 — Separate "own" from "decide" from "defer".** Incident tools never collapse
  ACK / RESOLVE / SNOOZE. Give questions the same three verbs; every deferring verb
  carries a **self-reviving timer** so nothing a captain touched is silently lost
  (PagerDuty snooze→triggered; FireHydrant; Grafana silence).
- **P2 — Escalate notification, never the decision.** No-response widens the blast
  radius (louder channel, promote severity, ping a backup) and lands in a loud
  terminal **UNHANDLED** state a human still owns — it must *never* let the XO's
  default fire *as if answered* (incident.io "Expired"; PagerDuty Auto-Pause's
  guaranteed breakthrough).
- **P3 — Recommended ≠ first ≠ default.** Surface the recommendation by a **confidence
  label**, not by position or pre-selection; require an active confirm (choosing-frame,
  no auto-submit). This is the direct fix for "option 1 usually right, not always"
  (NN/g primacy; GOV.UK "most-common-first reinforces bias"; default-nudge research).
- **P4 — Prominence tracks confidence.** High confidence → highlight + one-key confirm;
  low confidence → **demote** the pick, elevate alternatives + "something else", and say
  "Not sure — please check" in plain words (NN/g AI-confidence; Renovate bands).
- **P5 — Confidence is a hedged rationale grounded in named evidence, never a naked
  number.** "High — 3 panes idle >15 min, git HEAD unchanged, reversible" beats
  "87%". Raw model self-scores are miscalibrated; surfacing them is itself overclaiming.
  And beware: a confidence badge on a *wrong* pick *increases* rubber-stamping — pair it
  with anti-anchoring (§7).
- **P6 — Authorize the exact rendered payload, never a paraphrase.** HITL doctrine
  (propose→approve→execute, action guards keyed to reversibility/cost) + inline diff
  review. This closes this repo's own "screen-read/buffer is not authorization" hazard:
  the card shows the literal bytes + which pane + cost badge; the human confirms *those*.
- **P7 — One append-only decision trail, many answering surfaces.** Console / Slack /
  terminal all write the same immutable row; a decision is **idempotent + stale-guarded**
  (a second surface sees "no longer required"). Never delete records (ServiceNow).

Anti-patterns to avoid (from the same streams): collapsing ack+resolve; snooze with no
expiry (silent-drop generator); auto-*deciding* on timeout; ML/opaque grouping that
buries a distinct question (use deterministic grouping first); batch that hides per-item
context or has no undo; self-approval on high-severity (the orchestrator that raised an
item must not auto-resolve it); confidence-as-precision-theatre; explanations that
persuade regardless of correctness (a plausible "why" is not a right "what").

---

## §5 · Additive fields on `nostromo.question/1` (no version bump)

All fields **optional with serde defaults** so an old broker's JSON still parses and an old
console ignores unknown fields (the `inbox.rs` forward-compat pattern). **Per this doc's own
additive rule the wire constant stays `nostromo.question/1`** — the rich fields already added
(`context`, the `effect`/`description` alias, per-option `recommended`) shipped on `/1` in #317
with serde defaults, so no `/2` is introduced or needed; the fields below extend the same `/1`.
Wire values `controller`/`worker` untouched; this is a *question* schema, orthogonal to the
role wire.

```jsonc
{
  "schema": "nostromo.question/1",                // additive on /1 — no version bump
  "id": "DALLAS-q17", "instance_id": "…", "callsign": "DALLAS",
  "severity": "high|routine",                 // + a derived urgency for sort/colour
  "question": "one-line headline (the scannable ask)",
  "context": [private quotation omitted],

  // ── options: label(scan)/description(tradeoff) discipline + rich extras ──
  "options": [
    { "key": 1, "label": "before the cert run",
      "description": "merge #6931 first so the cert run picks up the new label regex",
      "effect": "one re-run avoided",          // kept for back-compat / 160-char digest
      "recommended": true,                     // SHIPPED (#317): per-option BOOL, not a position
      "preview": { "kind": "diff|table|command|file-tree|markdown|html",
                   "title": "…", "body": "…" } // optional, per-option, persisted
    }
  ],
  "multi_select": false,                        // genuine multi-pick single questions

  // ── the decision layer AskUserQuestion has none of ──
  "confidence": { "band": "confident|likely|best-guess|unsure",  // plain words, not %
                  "evidence": ["3 panes idle >15m", "git HEAD unchanged"],
                  "reversible": true, "blast_radius": "low|medium|high",
                  "est_cost": "A$0" },
  "consider_opposite": "the strongest case AGAINST the recommended option",  // §7

  // ── threading (a decision that spawns a clarifying question) ──
  "thread_parent": "DALLAS-q17",               // null for a root question
  "follow_ups": ["DALLAS-q19"],

  // ── lifecycle + defer, hardened ──
  "asked_at": 0, "seq": 0,
  "status": "open|acked|answered|snoozed|held|expired|withdrawn",
  "snooze_until": 0,                            // self-reviving timer (P1)
  "escalation": { "level": 0, "expired": false }, // notification-only (P2)
  "group_id": "cert-run-ordering",             // deterministic same-decision grouping

  // ── answer + immutable provenance trail (P7) ──
  "answer": { "text": "…", "option_key": 1, "edited_from_recommended": false,
              "by": "console:laptop|slack:<user>|terminal|flag:<bot>",
              "surface": "console|slack|terminal|api", "reason": "optional/prompted",
              "at": 0 },
  "history": [ { "event": "opened|snoozed|escalated|answered|acked|overridden|reopened",
                 "actor": "…", "reason": "…", "at": 0, "model_ver": "…", "plan_ver": "…" } ],
  "ack_at": 0, "slack_ts": "…", "flag_candidates": [ … ]  // kept
}
```

Caps stay from §9.6.1 (≤20 open/ship, ≤9 options, ≤6 asks/10 min, secret-shape redaction; a
30-day `RETENTION_MS` + `prune()` **exist but are not yet wired into any cycle, and no archive
is written** — the questions `prune()` has no runtime caller on `main`). `preview.body`/`context` are text, rendered never as raw HTML
except a **hard-sanitised** html preview kind (strip more than AskUserQuestion's
script/style/DOCTYPE minimum) — and even then only on the console, never in Slack.

**Preview rendering contract (per `kind`)** — the one under-specified DoD topic, pinned here so
Phase 7 has a build target: `diff` → red/green line-prefix in a mono box; `table` → box-drawn
ASCII grid; `command` → fenced mono block; `file-tree` → indented glyph tree; `markdown` → a
limited inline subset (headings / lists / fenced code, **no raw HTML**); `html` → a hard
allowlist of `<b> <i> <code> <pre> <ul> <ol> <li> <br>` with **no attributes**, everything else
stripped, **console-only** (never relayed to Slack). `diff`/`table`/`markdown` are the cheap,
injection-safe kinds and may land earlier than the `html` kind.

---

## §6 · UX — the scrollable console inbox (ASCII mockups)

Retro monochrome console aesthetic (matches §9.7). Digit keys `1–9` already pick options,
so **all verbs are letters** (§6.5).

### §6.1 · The queue (default QUESTIONS screen)

```
┌─ FLAG BRIDGE ▸ QUESTIONS ─────────────────── ?4 pending · 3 ships · 1 UNHANDLED ─[S: send 0]─┐
│  ship        sev   age   question                                         rec   conf   ▐     │
│▶ ▌DALLAS    ●HIGH  38m   Merge #6931 before or after the cert run?        (1)   ◆likely  ✎   │  ← focus (▶), staged (✎)
│  ▌KANE      ●HIGH   3h   GO for paid AWS run 11 (~A$40)?                   hold  ◇unsure     │  ← low conf → rec demoted
│  ▌RIPLEY    ○rout  12m   Split the PR into A+B or ship A only?             (1)   ◆confident  │
│  ▌LAMBERT×2 ○rout   5m   Which flaky test to quarantine first?  [2 ships]  (2)   ◆likely     │  ← grouped, fan-out ×2
│  ▌ASH       ⚠UNHDL 46m   (escalated — no answer; backup pinged)           —     —           │  ← P2 terminal state
│                                                                                              │
│ j/k move · o expand · 1-9 pick · a answer · d defer · x mark · / filter · ⌘K palette · ? help│
└──────────────────────────────────────────────────────────────────────────────────────────────┘
```

Row = **provenance at a glance**: ship colour-band + callsign · severity glyph
(●HIGH red / ○routine dim / ⚠UNHANDLED) · age · headline · recommended option key ·
**confidence chip** (◆confident/likely, ◇best-guess/unsure) · a staged ✎ marker. Grouped
same-decision questions collapse to one row with a `×N` fan-out. Sort: severity → age;
HIGH pinned to top; UNHANDLED pinned and loud.

### §6.2 · Expanded card (`o`/`Enter`) — the decision surface

```
┌─ DALLAS-q17 · HIGH · asked 38m ago · XO(controller) idle 41m · git HEAD abc123f ──────────────┐
│ Merge #6931 before or after the cert run?                                                       │
│                                                                                                │
│ CONTEXT  The cert run needs the label regex; #6931 changes it. Merging AFTER means a re-run.   │
│                                                                                                │
│ (1) before the cert run          merge #6931 first so the run picks up the new regex           │
│      ◆ likely · reversible · low blast-radius · A$0                                             │
│      ┌ preview (diff) ───────────────────────────────────────────────┐                        │
│      │  - LABEL_RE = r"cva-\\d+"                                        │                        │
│      │  + LABEL_RE = r"cva[-_]\\d+"                                     │                        │
│      └───────────────────────────────────────────────────────────────┘                        │
│ (2) after the cert run           run now on the old regex, merge later; one extra run          │
│                                                                                                │
│ WHY (1)   3 signals: cert-run depends on the regex · #6931 is green · change is reversible.     │
│ BUT       consider the opposite → if the run is already queued, (2) avoids cancelling it.       │  ← §7 anti-anchoring
│                                                                                                │
│ or ─ [ a: type something else … ]     [ w: reply to the XO (ask back) ]                         │
│ [Enter/1: stage "before"]   [d: defer 30m]   [WHY↗ ship view]                                   │
└──────────────────────────────────────────────────────────────────────────────────────────────┘
```

The card shows the **literal option payloads + a rendered preview** (P6: authorize the
bytes, not a paraphrase), the **evidence-grounded WHY**, and — for HIGH/irreversible — a
**consider-the-opposite** line and the runner-up, so the sole decider isn't anchored on
the pick (§7). Free-text and "ask the XO back" are first-class, set off with an `or`
divider (GOV.UK radios).

### §6.3 · Low-confidence card (prominence tracks confidence, P4)

```
┌─ KANE-q9 · HIGH · 3h · ◇ UNSURE — please check ───────────────────────────────────────────────┐
│ GO for paid AWS run 11 (~A$40)?                                                                 │
│ The XO is NOT confident: run 10 partially failed; cause not yet root-caused.                    │
│ (1) GO  (~A$40, NOT reversible)      (2) hold — root-cause first   ← equal weight, none pre-picked│
│ ⚠ paid + irreversible → confirm repeats ship+question+cost on send; the XO cannot self-approve. │
└──────────────────────────────────────────────────────────────────────────────────────────────┘
```

No pre-selection; the recommendation is **demoted** to co-equal; the cost/reversibility
badge and a hard confirm gate the irreversible path (P6). (Note: a GO here still requires
the §9.6.1 keystroke oracle + `quoted_operator_text`.)

### §6.4 · Stage → SEND (answer-together batching, the operator's explicit ask)

Answering **stages** into an outbox; it does not transmit. A deliberate `S` flushes all;
a short undo toast guards it (Superhuman drafts + git-staging model).

```
 … after picking answers on 3 cards …
┌─ OUTBOX (staged, not sent) ─────────────────────────────────── [S] SEND 3 · [u] undo ─┐
│  DALLAS-q17  → (1) before the cert run                                                  │
│  RIPLEY-q3   → (1) A+B                                                                  │
│  LAMBERT-q41 → (2) quarantine test_foo   [applies to 2 ships in the group]             │
│  ⚠ 1 of these is HIGH → SEND will confirm it individually.                              │
└────────────────────────────────────────────────────────────────────────────────────────┘
   sent → toast: "3 answers delivered · u to recall (8s)"   footer: focus KANE | 2 marked | 0 staged
```

Batch rules: mark (`x`/Space) + range (`V`+`j/k`) → `A` batch-answer-same-option for a
group, `D` batch-defer, `S` send-all-staged. Irreversible/HIGH items still confirm
individually inside the batch (never swept in); an undo window recalls the whole batch;
the footer always shows `focus | N marked | M staged | filter` so no stage is invisible
(k9s sticky-mark trap). Snapshot the staged set at send so a mid-triage arrival can't be
sent half-composed.

### §6.5 · Keymap (letters for verbs; digits reserved for option-pick)

| Class | Keys |
|---|---|
| Navigate | `j`/`k` (±↑↓) move · `n`/`p` next/prev **same ship** · `gg`/`G` top/bottom · `Esc` close |
| Inspect | `o`/`Enter` expand · `/` live filter (ship / keyword / `!urgent`) · `:` jump (`:w3`) · `⌘/Ctrl-K` palette · `?` help overlay |
| Answer (stages) | `1`–`9` pick option · `a` free-text · `w` reply-to-XO (thread) · `s` skip/leave-open · `d` defer/snooze picker |
| Multi-select | `x`/`Space` mark · `V`+`j/k` range · `*` select-menu (all / this-ship / urgent) · `Ctrl-\` clear marks |
| Batch | `A` batch-answer-option · `D` batch-defer · `S` **SEND ALL staged** (`⌘/Ctrl-Enter` alias) |
| Safety | `u` undo last · `U`/`Shift-Z` undo whole batch |

Modeless on the hot path (single unshifted letters act in list view); only `/`, `:`, and
compose are true input modes, each with an on-screen mode indicator + universal `Esc`.
`?` overlay + palette make the map self-teaching (Gmail `?`, Superhuman ⌘K).

### §6.6 · Follow-up thread + decision history

```
┌─ DALLAS-q17 (answered "before" 14:12 · console:laptop) ───────────────────────────────┐
│  └─ DALLAS-q19  the regex also matched cva_test — include it?   ○routine · 2m · ◆likely │  ← threaded child
│                                                                                         │
│  HISTORY  opened 13:34 · escalated 14:04 (age) · answered 14:12 console:laptop          │
│           "before the cert run" · reason: "avoid the re-run" · plan v source-revision-0369           │
└─────────────────────────────────────────────────────────────────────────────────────────┘
```

A `WHY↗` on any answered card opens its immutable history (contestable: the human may log
"reopened because…"). An `H`/answered-history filter recalls closed decisions
(GitHub `is:done`).

---

## §7 · The anti-bias core (the operator's actual pain: "option 1 usually right, not always")

This is the highest-leverage part of the redesign; the research is unusually unanimous.

1. **Break the recommended/first/default stack (P3).** Keep a **stable, decision-logical
   option order** (never "recommended-first" — GOV.UK flags most-common-first as
   bias-reinforcing). Mark the recommendation by a **confidence label on the option**,
   not by position, and **never pre-select or auto-submit** it. The fast path is
   "recommended is highlighted → one key to *confirm*", i.e. a *choosing* frame, not an
   accepted default.
2. **Prominence tracks confidence (P4/P5).** High → highlight + one-key confirm.
   Low → demote the pick to co-equal, elevate alternatives + "something else", print
   "Unsure — please check" (§6.3). This directly encodes "usually right, *not always*."
3. **Confidence is evidence, not a number (P5).** Plain band + the named signals behind
   it; a numeric/bar is at most secondary. The band is **calibrated against outcomes**
   (did accepted "confident" picks actually hold?), because a raw LLM self-score is
   miscalibrated and surfacing it is overclaiming.
4. **Anti-anchoring on high-stakes (the sharpest finding).** A confidence badge on a
   *wrong* pick measurably *increases* agreement, and humans anchor on the first thing
   shown (the AI's pick), worse under time pressure — automation bias overturned ~7% of
   correct independent human judgments in one study. So for HIGH/irreversible cards:
   surface a **consider-the-opposite** line (strongest case *against* + the runner-up),
   and optionally **collapse the recommendation until the evidence has been seen**. Keep
   routine low-stakes cards fast; spend the friction only where a wrong pick is costly.
5. **Reduce per-question difficulty (defeat satisficing).** One decision per card, short
   positively-framed labels, minimal options, no leading phrasing (reverse-test it), a
   compound decision split into a short sequence. Lower difficulty converts the fast path
   from "skip + accept option 1" into "read + confirm".
6. **Real escape hatches, not afterthoughts.** "Something else" (free-text) **and**
   [private quotation omitted] are first-class, `or`-divided, reachable in one key —
   so satisficers and uncertain captains aren't funnelled into option 1.

---

## §7.5 · Answer provenance — author-kind, and why AskUserQuestion has none (SHIPPED)

The operator's directive names **provenance/author-kind** explicitly, and it is the single
capability that most sharply separates our tool from AskUserQuestion. AskUserQuestion has **no
notion of who answered**: whatever arrives in the session — a human keystroke, a delegated
subagent, a pasted line, a prompt-suggestion the harness synthesised — *is* the answer. There is
no author, no authorization, no way to refuse a wrong source. For a fleet where the answer can
carry a paid/irreversible GO, that is the exact hazard this repo already caught on its own input
path ("a screen-read / buffered line is **never** authorization" — CLAUDE.md). Our tool closes it
on the ANSWER path, and it is **already shipped**, not future design.

**Two properties, both broker-owned and unspoofable by the answering surface.**

1. **`by` is stamped by the broker, never supplied by the client** (`broker/src/questions.rs:149`
   — `Provenance stamped by the broker, never the client`). An answer records exactly one of
   `console:<label>` · `slack:<user>` · `terminal` · `flag:<bot_id>`. A surface cannot claim to
   be someone else; the broker writes who it actually was.

2. **Every Slack reply is classified by `author_kind` + `is_operator` before it can become an
   answer** (`broker/src/inbox.rs`, the 20 s Fleet-Inbox loop; the fields come from
   `slack_poll`, `broker/src/mcp.rs`). For a reply that parses as an answer to an open question:

   | reply author | `author_kind` / `is_operator` | disposition |
   |---|---|---|
   | an allowlisted operator | `user`, `is_operator=true` | **becomes the answer** (`by: slack:<user>`), **first reply wins** — the store refuses a second |
   | any **bot** | `author_kind=bot` | **NEVER an answer** — recorded as a `flag_candidate` for the controller's FLAG rules, quarantined (R-3.1: *a bot is never the operator*) |
   | a non-allowlisted human | `user`, `is_operator=false` | **ignored** |
   | NOSTROMO's own `🛰️` post, or a duplicate-callsign ask we did not mint | — | **skipped** — never read as a reply |

   `is_operator` is true **only** for a `user` message whose author is in the broker's operator
   allowlist (`~/.observer-term/slack-operators.json`); it is impossible for a `bot` author
   (`broker/src/mcp.rs` `slack_poll` contract). The allowlist + author-kind gate is the mechanical
   form of "a single explicit operator GO is full authorization" — it proves the GO came from the
   operator, not from an agent narrating one.

**Why this is the AskUserQuestion-beating differentiator, stated plainly.** AskUserQuestion would
execute a delegated agent's or a bot's "1" exactly as it executes the human's. Our tool cannot:
a bot's message is structurally incapable of answering (it is filed as a flag-candidate the
controller may act on, but never as the decision), and only an allowlisted human's first reply
resolves the question. This is answer-provenance as a *security control*, not a display column —
and it composes with §7's anti-bias core (which governs how the RECOMMENDATION is presented) and
§8's never-block model (which governs what happens with NO answer). Together: provenance decides
*whether an answer counts*, anti-bias decides *how the choice is framed*, never-block decides
*what proceeds without one*.

**v2 adds on top of the shipped gate** (none of these exist yet, all additive): surfacing the
classified author in the decision `history[]` (`{actor, surface, author_kind}`) so the audit trail
records not just *what* was decided but *who was proven to decide it*; a visible per-answer
provenance chip on the answered card (`slack:reviewer` / `console:laptop` / `flag:BFLAG(candidate)`); and
extending the same allowlist gate to the console/terminal answer surfaces, so a control-armed but
non-operator console session is held to the same `is_operator` bar the Slack path already enforces.

---

## §8 · Never-block + safe-defaults (the fleet invariant, stated precisely)

The operator's list says "safe defaults" **and** "never block". The incident-tooling
research resolves the tension sharply, and it matters because it's easy to get wrong:

- **The console never auto-decides a captain's answer.** No-response escalates
  **notification** only (louder channel, promote severity, ping a backup human) and
  finally lands the question in a loud **UNHANDLED** terminal state a human still owns.
  This mirrors PagerDuty/incident.io/FireHydrant: escalation widens the blast radius; it
  never resolves the decision for you.
- **What keeps a ship moving is the XO's own explicit, reversible, auditable default** —
  declared *by the ship when it asks* ("if unanswered in 30 min I will proceed with (1),
  which is reversible"), recorded in `history`, and only ever a **reversible** action.
  An irreversible/paid decision has **no** auto-default — it waits, loudly. This is the
  one place a ship proceeds without an answer, and it is the ship's declared fallback,
  never the console picking for the captain.
- **Defer never drops (P1).** `snooze_until` self-revives the question into the queue
  with a "was-snoozed" badge; `HELD` items (likely to self-resolve — e.g. the ship
  answers itself) stay **visible but dimmed** with a guaranteed breakthrough timer
  (PagerDuty Auto-Pause), promoting to the live queue if unresolved.
- **The "cannot-see vs nothing-pending" half already ships (OP-15).** `flagbridge/src/digest.rs`
  states freshness FIRST and refuses to say "No questions pending" while a ship is unread
  (#348/#365/#376/#379/#382). Only the escalation-level ladder + a loud terminal `UNHANDLED`
  status remain future.
- **A pre-mint HELD + re-attempt spool already ships (#422).** A question that cannot be
  *minted* (e.g. `callsign-required` at broker start) is spooled in `PendingAsk` and retried
  on the inbox cycle (`drain_pending`), not dropped — the never-lose-**at-mint** half. This is
  **distinct** from Phase 5's `held` *status* below (a dimmed *live* question with a breakthrough
  timer), which is still future; do not read one as the other.
- **Idempotent, stale-guarded, first-to-broker-wins** is already the §9.6.1 rule; keep
  it — a second surface sees "already answered at 14:12", the trail records the winner.
- **Concurrency = the `defer` model (§2).** Every `ask_operator` is a deferred, queued
  object; the ship keeps working; console/Slack/terminal reconcile asynchronously.

---

## §9 · Phased implementation plan (mapped onto flagbridge; builds on v1)

Ownership per MASTER_PLAN §4: **broker schema/tools = w1**, **console UI + digest = w4**,
**bridge proxy + `flag-wire` envelope = w2**, **term (its own DOCKING/console chrome) = w3**.
Everything additive; the `flag-wire question` envelope is versioned, not broken. Each phase
is independently shippable and gate-checkable from the box (a real question round-trips).

- **Phase 0 — v1 — SHIPPED (#308 console + #317 broker producer).** context paragraph +
  preferred-first MC + "something else" all render live; this doc starts *after* it.
  (#496 only added a served-surface assertion gate, not a rendered feature.)

- **Phase 1 — richer option + decision fields (additive on `nostromo.question/1`).**
  - *broker* (`broker/src/questions.rs`): **SHIPPED (#317):** serde-defaulted `context`,
    `options[].effect` with `#[serde(alias="description")]`, and a per-option
    `recommended: bool`; `ask_operator(question, severity, context?, options_json?)` — the
    recommendation rides per-option INSIDE `options_json`
    (`{key,label,effect|description,recommended?}`), NOT as a top-level arg. **REMAINING:**
    `confidence{band,evidence,reversible,blast_radius,est_cost}` and `consider_opposite`
    (neither exists on `main` yet), added additively on `/1` — either extending `options_json`
    or a new optional `confidence` arg (no `/2` bump).
  - *console* (`flagbridge/src/inbox.rs` + `viewer/assets/questions.mjs`): render the
    label/description split, the confidence chip, WHY + consider-the-opposite; **prominence
    tracks confidence**; never pre-select (§7). *Gate:* a `/2` question renders on the card;
    a `/1` question still renders (back-compat).

- **Phase 2 — tabular provenance-column layout + keyboard triage (§6.1, §6.5).**
  *(The base scrollable cross-ship CARD inbox already ships in `#qlist`; this phase adds the
  column layout, grouped ×N rows, and the §6.5 keymap — no inbox keydown handlers exist today.)*
  Console-only; consumes the existing 1 Hz `question{…}` fan-out. Provenance columns,
  severity/age sort + colour, grouped-fan-out rows, the full keymap, `?`/palette,
  the footer status line. *Gate:* 8–10 ships' questions triaged in one keyboard pass;
  `node --test` over the render/sort/keymap model (the `questions.mjs` pattern).

- **Phase 3 — stage→send batching + deterministic grouping (§6.4).**
  *(A bulk `ANSWER ALL` already ships (#308); a stage→send `QuestionsScreen`/`prepareSend`
  model already lives in `questions.mjs` but is **unwired** into `app.js`/`index.html`
  (exercised only by `node --test`). Phase 3 = wire + extend that model into an outbox/undo/
  grouping UI, not net-new batching.)*
  Console outbox + `S` send-all + `u`/`U` undo; `group_id` deterministic same-decision
  grouping (same decision-class + same repo/ship, **not** ML); batch-answer a group in one
  action; HIGH/irreversible items confirm individually inside a batch. Broker: idempotent
  answer already guards double-fire. *Gate:* stage 3, SEND once, one answer fans to a
  2-ship group, undo recalls the batch.

- **Phase 4 — decision history / audit + provenance record (P7).**
  - *broker*: extend the JSONL decision rows into a per-question `history[]`
    {event, actor, surface, reason, model_ver, plan_ver, at}; never delete; **wire the existing
    `RETENTION_MS`+`prune()` into a broker cycle and write `questions-archive-YYYY-MM.jsonl`**
    (present as method + comment only today, no caller); expose `GET /questions/:id/history`.
  - *console*: the WHY↗ history view + an answered-history (`is:done`) filter +
    contestability ("reopened because…"). *Gate:* every answer produces an append-only row;
    the history view reconstructs "answered by X at T, reason".

- **Phase 5 — never-block hardening: snooze/HELD timers + notification escalation (§8).**
  - *broker*: `status` gains `snoozed|held`; `snooze_until` self-revive; `escalation.level`
    (notification-only) with backup-operator ping via the existing Slack allowlist; the
    XO's declared **reversible default** recorded on ask and only ever reversible.
  - *console/digest* (`flagbridge/src/digest.rs`): UNHANDLED shown loud; digest reflects
    snoozed/held/escalated. *Gate:* a snoozed question re-appears on time; no-answer HIGH
    escalates notification and NEVER auto-resolves; a reversible default is audited as the
    XO's, never the console's.

- **Phase 6 — anti-bias + confidence calibration (§7).**
  - *broker/skills* (`.claude/commands/tick.md` `ask_operator` guidance): the XO must
    emit `confidence` + `evidence` + `consider_opposite`; a calibration audit compares
    accepted "confident" picks against outcomes (a super-tick job) and down-weights an
    over-confident XO. *console*: consider-the-opposite + collapse-recommendation on
    HIGH; edit-in-place of the recommended option before send (Magentic-UI co-planning).
    *Gate:* a HIGH card shows the opposite case; a low-confidence card demotes its pick;
    the calibration report exists.

- **Phase 7 — inline previews + follow-up threading (§6.2, §6.6).**
  - *wire/bridge* (w2, `flag-wire`): the `question` envelope carries `options[].preview`
    + `thread_parent`/`follow_ups` (versioned add).
  - *broker*: `ask_operator` accepts a typed `preview` per option + threaded follow-ups;
    `answer_question` may spawn a child clarifying question (info-gain-gated, not reflexive).
  - *console*: render diff/table/command/file-tree/markdown previews inline, hard-sanitised
    html; the threaded child + parent linkage. *Gate:* a diff preview renders in-card; an
    answer spawns a threaded clarifying question that closes on answer.

**Open sequencing decision (for the operator, not silently reordered).** §7 is called "the
highest-leverage part" and encodes the operator's #1 named pain ("option 1 usually right, not
always"), yet its sharpest affordances (consider-the-opposite on HIGH, no pre-select,
prominence-tracks-confidence) sit in **Phase 6**, after the plumbing. Option: pull those RENDER
affordances forward into **Phase 1** alongside the `confidence` field, leaving only the
outcome-*calibration* audit in Phase 6 — so the anti-bias fix ships with the first rich card
rather than last. Flagged rather than reordered because it trades earlier user-visible value
against a larger Phase 1.

**Coordination note:** Phases 1/4/5/6 touch the **broker** (w1, seam owner of the
question object + `ask_operator`); Phases 2/3/7-console are **w4**; Phase-7 wire is **w2**.
The controller relays each interface (the `/2` field set; the `flag-wire question`
envelope bump) between lanes exactly as it did for `nostromo-wire`/pairing. w3 (term)
only touches the term's own DOCKING/console chrome if the inbox is embedded there.

---

## §10 · Risks & open decisions (for the operator)

- **"Safe default on timeout" is a trap** unless it is the XO's *own reversible* default
  with the question staying open (§8). Confirm: the console must NEVER auto-answer. (This
  doc assumes so.)
- **Confidence can backfire** — a badge on a wrong pick increases rubber-stamping. The
  anti-anchoring affordances (§7.4) are load-bearing, not decoration; and the band must be
  **calibrated**, not the model's raw self-score. Open: how much friction to spend on
  HIGH cards (collapse-until-seen vs. just consider-the-opposite).
- **Grouping mis-merge buries a distinct question.** Start deterministic
  (decision-class + repo), never ML; a grouped row must expand to each member.
- **HTML previews are an injection surface.** Prefer diff/table/markdown; if html is
  allowed, sanitise well beyond AskUserQuestion's minimum and only on the console (never
  relayed to Slack). Redaction of secret-shaped strings (§9.6.1) applies to previews too.
- **Batch is powerful and dangerous.** Irreversible/HIGH items must confirm individually
  inside a batch; keep the undo window; snapshot staged answers at send.
- **Scope creep vs v1.** Phases 1–2 are the high-value near term; 5–7 are the long arc.
  Ship in order; each is independently useful.

---

## §11 · Sources (peer patterns; fetched 2026-09-06)

- **AskUserQuestion / Agent SDK** — Handle approvals & user input:
  https://code.claude.com/docs/en/agent-sdk/user-input · tool description mirror:
  https://github.com/Piebald-AI/claude-code-system-prompts · guide:
  https://smartscope.blog/en/generative-ai/claude/claude-code-askuserquestion-tool-guide/
- **Incident / on-call** — PagerDuty incidents & Auto-Pause & Intelligent Alert Grouping:
  https://support.pagerduty.com/main/docs/incidents ,
  https://support.pagerduty.com/main/docs/auto-pause-incident-notifications ,
  https://support.pagerduty.com/main/docs/intelligent-alert-grouping · incident.io
  escalation statuses: https://docs.incident.io/on-call/escalation-statuses · FireHydrant
  escalation policies: https://docs.firehydrant.com/docs/signals-escalation-policies ·
  Opsgenie alerts list: https://support.atlassian.com/opsgenie/docs/navigate-the-alerts-list/ ·
  Grafana OnCall alert groups: https://grafana.com/docs/oncall/latest/
- **Approval / decision queues** — Renovate Merge Confidence:
  https://docs.renovatebot.com/merge-confidence/ · GitHub Environments review:
  https://docs.github.com/actions/managing-workflow-runs/reviewing-deployments ·
  GitHub merge queue:
  https://docs.github.com/en/pull-requests/collaborating-with-pull-requests/incorporating-changes-from-a-pull-request/merging-a-pull-request-with-a-merge-queue ·
  Spinnaker Manual Judgment: https://spinnaker.io/docs/reference/pipeline/stages/ ·
  Gerrit labels/submit-requirements: https://gerrit-review.googlesource.com/Documentation/config-labels.html ·
  Slack Workflow approvals: https://docs.slack.dev/tools/deno-slack-sdk/guides/creating-an-interactive-message/ ·
  ServiceNow/Jira approvals: https://support.atlassian.com/jira-service-management-cloud/docs/what-are-approvals/
- **Choice architecture / form UX** — NN/g Primacy Effect:
  https://www.nngroup.com/videos/primacy-effect/ · NN/g 4 Principles to Reduce Cognitive
  Load: https://www.nngroup.com/articles/4-principles-reduce-cognitive-load/ · NN/g
  Progressive Disclosure: https://www.nngroup.com/videos/progressive-disclosure/ · GOV.UK
  Designing good questions: https://www.gov.uk/service-manual/design/designing-good-questions ·
  GOV.UK Radios: https://design-system.service.gov.uk/components/radios/ · Krosnick
  satisficing (Handbook of Survey Research) · display AI confidence in words:
  https://uxuiprinciples.com/en/principles/confidence-indicator-display
- **Keyboard triage** — Superhuman shortcuts: https://nickgray.net/superhuman/ &
  undo-send: https://blog.superhuman.com/how-to-undo-sent-email/ · Gmail hotkeys:
  https://www.getmailbird.com/gmail-keyboard-shortcuts-2026-the-complete-hotkeys-list-for-power-users/ ·
  Linear select issues: https://linear.app/docs/select-issues · k9s hotkeys:
  https://k9scli.io/topics/hotkeys/ · fzf: https://github.com/junegunn/fzf
- **AI provenance / confidence / HITL** — Magentic-UI: https://arxiv.org/abs/2507.22358 ·
  HITL tool approval: https://matheuspalma.com/blog/human-in-the-loop-llm-tool-approval-production ·
  Shape of AI follow-up: https://www.shapeof.ai/patterns/follow-up · FINOS AIR
  decision-audit: https://air-governance-framework.finos.org/mitigations/mi-21_agent-decision-audit-and-explainability.html ·
  automation bias / anchoring: https://arxiv.org/abs/2603.11821 ,
  https://www.sciencedirect.com/science/article/pii/S0268401225000076 · confidence-cues
  amplify wrong agreement: https://www.sciencedirect.com/science/article/pii/S2949882126000587

---

*Research method: six parallel domain sweeps (WebSearch + WebFetch), each returning
source-grounded patterns mapped onto the Fleet Inbox, synthesised against the live
`main` schema/UI (tracked files above) and cross-referenced to the operator-local, gitignored
MASTER_PLAN §9.6.1/§9.7. No code changed.*

*Reconciled against `main` on 2026-09-07 (§"Shipped since #306" banner at the top): v1 landed
(#308/#317); every code claim re-derived from `origin/main` and cited by PR.*
