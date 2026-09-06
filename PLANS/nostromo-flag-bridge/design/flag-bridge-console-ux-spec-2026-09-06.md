# Flag Bridge console — UX review + design spec (2026-09-06)

**Author:** NOSTROMO controller (operator directive 2026-09-06: [private quotation omitted]).
**Owner for implementation:** Crew w4 (`/home/reviewer/src/cso-w4/flagbridge/viewer/`), embedded via `rust_embed` → rebuild + redeploy `/usr/local/bin/nostromo-flagbridge`.
**Design target:** `PLANS/nostromo-flag-bridge/design/flag-bridge-console-lcars-mockup.html` + `flag-bridge-console-mockup.html` (the validated look). This spec ADDS what those mockups never designed: narrow widths and empty states.
**Evidence:** `reports/orchestrator/ux-review-2026-09-06/` (operator screenshot, live 625px + 390px captures, `layout-facts.json`) and the five-lens review appended in §9.

---

## 1. What the operator saw, and why (root causes — measured, not inferred)

The operator's screenshot (`00-operator-report.png`) shows only the left LCARS rail slab + the footer; the main area is black. Reproduced live at 625px and 390px (`01-*.png`, `02-*.png`):

| # | Defect | Root cause (file:line, live viewer on origin/main #322) |
|---|---|---|
| R1 | Header chips + `ONLINE / SETTINGS / LOG OUT` buttons **overlap the FLEET WALL heading** and the "dock one below" note (text garbled: "ips… et — dock one below") | `index.html:242` LCARS body grid uses a **fixed** sweep row `grid-template-rows:var(--sweep-h) 1fr auto` (56px). `.cmdbar` (`:72`) does `flex-wrap:wrap`, so at narrow widths it wraps to 2–3 rows that are **taller than the 56px row** and paint over the `main` area below. |
| R2 | A **giant purple slab** dominates the left; the rail is 120px wide even on a 390px phone (main squeezed to **246px**) | `index.html:238` `--rail-w:120px` fixed at every width; `:242` has **no `@media`** for the LCARS body grid at all (only the non-LCARS `main.workspace` collapses, `:91`); `:258` `.lc-grow{flex:1}` fills all remaining rail height (rail = 100vh via `min-height:100vh`), so with an empty main the decorative block becomes the largest element on screen. |
| R3 | **Black void** where the fleet should be | `app.js:139` the 0-ships state is a single 11.5px `.ghost-note` ("No ships docked yet — dock one below.") in the section head; `#wall` renders `h:0`; `#drillview` renders a panel titled "—" with an empty body. Nothing was ever designed for zero ships. |
| R4 | Footer text wraps mid-word at 390px | `:260` `#lcars-foot` two spans + `.sp{flex:1}` in a 246px column. |
| R5 | Sections "in a different place" / settings "never go away" (earlier report, now fixed by #322 for wide screens) | On narrow widths the two-column workspace stacks `section.col` THEN `aside.col`, so **the Fleet Inbox (the highest-attention surface) lands below the entire drill-in panel** — off the first screen. |

Non-visual defects found reading the source (to be confirmed by the review lenses, §9):

| # | Defect | Where |
|---|---|---|
| I1 | The 2 s poll **rebuilds `#qlist` and `#wall` via `innerHTML` every tick** — a half-typed free-text answer, a chosen radio, or a focused Answer button is destroyed every 2 s. (The controller's own deep test only passed with all timers frozen.) | `app.js` `renderQuestions` (~`:462-466`), `renderFleet` (`:141-142`) |
| I2 | `renderFleet` chips show `0 ships · 0 online · 0 stale · 0 dark` at zero ships — four zeros say nothing | `app.js:132-137` |
| I3 | Per-ship `/api/ships/<id>` 404 is logged to the console with no UI feedback | `selectShip` / `renderDrill` |
| I4 | Rail pills are plain `href="#…"` jumps with no current-section state (mockup shows `sel`) | `index.html:358-361` |

## 2. Design principles (what every fix must honor)

1. **One dense unified dashboard at every width.** Same five blocks in the same priority order everywhere — Fleet Wall → Fleet Inbox → Ship (drill-in) → Dock → Fleet Link. A phone gets the same console, stacked; never a different app.
2. **Frame serves content.** The LCARS elbow frame (sweep / rail / foot) is chrome with a fixed budget. Content gets everything else. A decorative block never grows at content's expense and never paints over content.
3. **Every state is designed.** 0 ships, 0 questions, 1 ship, no plan loaded, dark/stale ship, 10+ ships, 25+ questions. A zero state tells the operator what this surface will show and what to do next.
4. **Attention first.** ⚑ open questions and dark/stale ships are in the first viewport at every width.
5. **Controls in one place.** In LCARS, `SETTINGS` / `LOG OUT` live in the rail (as the mockup draws them, pills 88/99); the sweep carries status only. Nothing in the header can ever overlap the workspace.
6. **Live data never fights the operator.** Polling patches the DOM by key; it never destroys focus, a typed answer, or a selection.

## 3. Layout system (LCARS) — three tiers

Tokens: `--sweep-h:56px --rail-w:120px --elbow:44px --foot-h:40px` (desktop). All rules below are scoped `[data-theme="lcars"]` unless stated.

| Tier | Width | Body grid | Rail | Sweep | Workspace |
|---|---|---|---|---|---|
| **Desktop** | ≥ 1181px | `"sweep sweep" / "rail main" / "rail foot"`, columns `var(--rail-w) 1fr`, rows **`auto 1fr auto`** (sweep row = content height, `min-height:var(--sweep-h)`) | vertical elbow leg: cap · FLEET 01 · INBOX 02 · SHIP 03 · DOCK 04 · grow · SETTINGS 88 · LOG OUT 99 · brand · cap | wordmark · fleet chips · ⚑ n · ● ONLINE | two columns `1.62fr 1fr` |
| **Compact** | 901–1180px | same areas; `--rail-w:96px`, `--elbow:32px` | same, pill font 12px, brand hidden | same | **one column, interleaved**: Wall · Inbox · Ship · Dock · Fleet Link (§3.2) |
| **Narrow / phone** | ≤ 900px (phone ≤ 700) | **`"sweep" / "rail" / "main" / "foot"`, one column** | **horizontal band** under the sweep: `FLEET · INBOX · SHIP · DOCK · ⚙ · ⏻` pills, `position:sticky; top:0`, no caps/grow/brand | wordmark + compact chips (numbers with dots, labels hidden ≤ 700) + ⚑ n + ● | one column, interleaved; wall cards full width; ≤ 700 `main` padding 10px, foot shows one span |

### 3.1 The sweep row fix (R1) — applies at EVERY width

```css
[data-theme="lcars"] body{grid-template-rows:auto 1fr auto}          /* was var(--sweep-h) — fixed → overflow */
[data-theme="lcars"] .cmdbar{min-height:var(--sweep-h);padding:8px 24px;row-gap:6px}
```
With `auto` the wrapped header rows push the workspace down instead of painting over it. Keep `flex-wrap:wrap`.

### 3.2 Interleaved single column (R5) — theme-independent (also crt/light/dark)

The two `.col` wrappers are kept for the two-column tiers; at ≤ 1180px they dissolve so the five blocks become direct grid children and can be ordered:

```css
@media (max-width:1180px){
  main.workspace{grid-template-columns:1fr}
  main.workspace .col{display:contents}
  #fleetview{order:1} #questionsview{order:2} #drillview{order:3} #dockview{order:4} #rosterview{order:5}
}
```
(`gap:18px` on `main.workspace` already spaces them; `.col`'s own gap is irrelevant under `display:contents`.)

### 3.3 Narrow LCARS body grid + horizontal rail (R2)

```css
@media (max-width:900px){
  :root[data-theme="lcars"]{--sweep-h:48px;--foot-h:34px}
  [data-theme="lcars"] body{grid-template-columns:1fr;grid-template-rows:auto auto 1fr auto;grid-template-areas:"sweep" "rail" "main" "foot";gap:6px;padding:6px}
  [data-theme="lcars"] #lcars-rail{flex-direction:row;flex-wrap:wrap;gap:6px;position:sticky;top:0;z-index:40;background:var(--ground);padding:2px 0}
  [data-theme="lcars"] .lc-cap,[data-theme="lcars"] .lc-grow,[data-theme="lcars"] .lc-brand{display:none}
  [data-theme="lcars"] .lc-pill{flex:1 1 auto;justify-content:center;min-height:44px;padding:8px 10px;font-size:12px;text-align:center}
  [data-theme="lcars"] .lc-pill .ix{display:none}                     /* numbers are desktop ornament */
  [data-theme="lcars"] .cmdbar{border-radius:24px 8px 8px 24px;padding:6px 16px;gap:10px 14px}
  [data-theme="lcars"] #lcars-foot{padding:0 16px;font-size:11px}
  [data-theme="lcars"] #lcars-foot .sub{display:none}                 /* "FLEET CONSOLE · LCARS" span */
}
@media (max-width:700px){
  [data-theme="lcars"] .cmdbar .chip .lbl{display:none}               /* wrap chip words in <span class="lbl"> */
  [data-theme="lcars"] .cmdbar .wordmark .tier{display:none}
  main.workspace{padding:10px;gap:12px}
  .fleet-wall{grid-template-columns:1fr}
}
@media (min-width:901px) and (max-width:1180px){
  :root[data-theme="lcars"]{--rail-w:96px;--elbow:32px}
  [data-theme="lcars"] .lc-pill{font-size:12px;padding:10px 10px}
  [data-theme="lcars"] .lc-brand{display:none}
}
```
Decision on `.lc-grow` at desktop: it stays `flex:1` — the continuous elbow leg IS the LCARS idiom and the mockup's `.grow` does the same. The "giant slab" only reads as a defect when the main area is empty (R3) or the rail is on a phone (R2); §4 and §3.3 remove both cases. Do NOT cap it at desktop (a capped grow leaves a black gap in the leg).

### 3.4 Sweep content + rail controls (principle 5)

- **Move `SETTINGS` and `LOG OUT` into the rail** as pills (mockup 88/99): add `<button class="lc-pill p4" id="railsettings">SETTINGS <span class="ix">88</span></button>` and `<button class="lc-pill p4" id="raillogout">LOG OUT <span class="ix">99</span></button>` after `.lc-grow`; bind both in `app.js` to the existing `openSettings` / logout handler. Hide the cmdbar copies in LCARS only: `[data-theme="lcars"] .cmdbar #settingsbtn,[data-theme="lcars"] .cmdbar #logout{display:none}`. Other themes keep them in the cmdbar (no rail there).
- Add the numbers to the four existing rail pills: `FLEET <span class="ix">01</span>`, `INBOX 02`, `SHIP 03`, `DOCK 04` (reorder SHIP before DOCK to match the block order). `.ix{opacity:.7;font-size:11px;margin-left:auto}`.
- Sweep keeps: wordmark, fleet chips (§4.1), ⚑ open count chip, `● ONLINE` link pill. Nothing else.
- **Current-section state (I4):** an `IntersectionObserver` over the five blocks toggles `.sel` on the matching rail pill (`[data-theme="lcars"] .lc-pill.sel{outline:2px solid var(--edge-selected);outline-offset:2px}`); pills use `scrollIntoView({block:'start',behavior:'smooth'})` and set `aria-current="true"`. Honor `prefers-reduced-motion` (behavior:'auto').

## 4. Empty states (R3, I2) — designed, not absent

### 4.1 Zero ships — the first-run hero, rendered INSIDE `#wall` in place of the grid

```
┌ ▚ NO SHIPS DOCKED ─────────────────────────────────────────────────┐
│ The Flag Bridge shows every NOSTROMO ship that docks here — its XO, │
│ crew, mission progress and the questions it needs answered.         │
│                                                                     │
│  01  On the ship, generate a docking code:  <code>…exact cmd…</code>│
│  02  Paste it into DOCK A SHIP → VERIFY                             │
│  03  DOCK — the ship appears here within ~10 s                      │
│                                                                     │
│  [ ⚓ DOCK A SHIP ]     (focuses #dockcode; on narrow, scrolls to it) │
└─────────────────────────────────────────────────────────────────────┘
```
- Markup: `<div class="wall-empty panel">` with `.eyebrow` title, a 64ch body line, an `<ol class="steps">` (three `<li>`s with `.n` 01/02/03 in the display face), a primary `<button id="emptydock" class="primary">⚓ DOCK A SHIP</button>`. Styled with the theme tokens (`--radius-panel`, `--accent` on the button, `--accent-3` eyebrow in LCARS) so it looks right in all four themes.
- **The docking-code command in step 01 must be the REAL one** — take it from `DEPLOY.md` / `ARCHITECTURE.md` on origin/main (the ship-side mint command), verified against the code, never invented. Render it in `<code>` with a copy button (`navigator.clipboard.writeText`, falls back silently).
- Section head: `FLEET WALL` eyebrow keeps `· 0 SHIPS`; drop the `.ghost-note` (the hero replaces it).
- Fleet chips at zero ships: render ONE chip `<span class="chip"><span class="dot dark"></span><b>NO SHIPS DOCKED</b></span>` instead of four zeros.
- Optional (P2, ≥ 901px only): two ghost cards after the hero — dashed `.ship.ghost` silhouettes with the card anatomy in `--text-ghost` and the text "awaiting ship" — so the operator sees the shape of what will appear. No fake ship names.

### 4.2 Drill-in with no selection / no ships
- Header title `SHIP · NONE SELECTED` (dot `.dark`), body a single `.feedempty` line: 0 ships → "No ship docked — dock one to see its XO, crew, live terminal and feeds here."; ships but none selected → "Select a ship on the Fleet Wall." The panel is content-height (`min-height:0`) — no black box.

### 4.3 Inbox with no questions
- `#qlist` → `<div class="qempty"><span class="qflag">⚑</span> No open questions. When an XO needs a decision it lands here — answer it in place.</div>` (12.5px, `--text-secondary`, flag in `--text-ghost`). Eyebrow keeps `· 0 OPEN`.

### 4.4 Fleet Link with no ships
- Keep the "no ships" row but style it `.feedempty` for consistency; bus log shows "no traffic yet".

### 4.5 Sparse-but-populated
- Ship with no plan: `.plan-pill.none` "NO PLAN LOADED" + mission line "awaiting a MASTER_PLAN" (already partly there — keep).
- 1 ship: the wall grid stays `auto-fill` (one card, left-aligned, not stretched to full width at desktop — `max-width:420px` on a lone card).

## 5. Interaction fixes (I1, I3)

### 5.1 Poll patching, not rebuilding (I1) — P1, must land with or right after P0
- `renderQuestions`: key each card by `question.id`; keep a `Map<id, {hash, el}>`. On each poll: append new cards, remove answered/withdrawn ones (with the 'answered' state, §5.2), and **re-render an existing card only if its content hash changed AND it is not "live"** — live = `card.contains(document.activeElement)` OR a radio in it is checked OR `.qfree` has text. Store draft text/selection in a `Map<id, draft>` as a belt-and-braces so even a forced re-render restores it.
- `renderFleet`: diff by `instance_id`; patch the card's text nodes/classes in place; preserve `.sel`; never `innerHTML` the whole wall unless the set of ids changed.
- The existing 2 s cadence stays; it is the rebuild, not the rate, that is the defect.

### 5.2 Answer feedback
- On `POST /api/questions/<id>/answer` success: the card flips to a compact "ANSWERED · <option label or free text> · <time>" state for ~8 s (then removed on the next poll that no longer lists it). On failure: inline `.err` line in the card "Couldn't send — <status>. Try again." and the Answer button re-enables. Never a silent failure.
- High-severity answers: no modal (the operator's single explicit pick is authorization), but the option row shows its `effect` line before Answer — already rendered; keep.

### 5.3 Ship fetch failure (I3)
- On `/api/ships/<id>` non-200: drill header sub-text `data unavailable (HTTP <n>) — retrying` in `--warn`; the card stays selected; retry on the next poll.

## 6. Readability / a11y baseline (apply throughout)
- Touch targets ≥ 44px on ≤ 900px: rail pills, `.qopt` rows, Answer/VERIFY/DOCK, settings Close.
- `:focus-visible{outline:2px solid var(--focus-ring);outline-offset:2px}` on every control (rail pills, ship cards, qopt, buttons, inputs).
- Rail: `<nav aria-label="Sections">`; pills get `aria-current`. Ship cards are `<button>`s (already) with `aria-pressed` for selected. The settings `dialog` traps focus and closes on Esc (verify; fix if not).
- Minimum text size on ≤ 700px: 12px (bump `.ghost-note`, `.eyebrow`, `.ship .foot`, `.feed .fh` from 10–11.5px to 12px under the phone query).
- `prefers-reduced-motion`: no smooth scroll, no card hover transform.
- Fonts: Antonio/Inter load from Google Fonts (`index.html:12`). A ship console on an isolated network gets the fallback stack silently. P2: self-host the two faces in `/assets/fonts/` (woff2, embedded by `rust_embed`) with the Google link as a fallback, so LCARS renders identically offline.

## 7. Implementation plan for the crew (w4) — ordered, one PR per step

**P0 — fix what the operator sees (index.html + small app.js):** §3.1 sweep row `auto`; §3.2 interleaved column; §3.3 narrow LCARS grid + horizontal rail band; §3.4 rail controls (SETTINGS/LOG OUT pills, numbers, SHIP/DOCK order, hide cmdbar copies in LCARS); §4.1–4.4 empty states (hero with the REAL docking command, drill/inbox/roster empties, single NO-SHIPS chip); footer `.sub` span; chip `.lbl` spans. Rebuild + redeploy. **Gate:** §8.
**P1 — live-data + feedback (app.js):** §5.1 keyed patching for questions + wall; §5.2 answered/failed states; §5.3 ship-fetch failure; §3.4 current-section observer. Rebuild + redeploy. **Gate:** §8 populated cases + a typed-draft-survives-poll check.
**P2 — polish:** ghost cards; self-hosted fonts; lone-card max-width; any §9 minor findings.

Rules of engagement: absolute paths only; `cargo build --release` under `flock /tmp/nostromo-cargo.lock` (OOM discipline — one Rust build on the box at a time); never end a headless turn waiting on a background task; commit the viewer, the spec (`PLANS/nostromo-flag-bridge/design/flag-bridge-console-ux-spec-2026-09-06.md`) and both mockups together; PR → merge green → redeploy (`sudo systemctl restart nostromo-flagbridge` after installing the binary; the TLS cert rotates and sessions reset — say so in the report).

## 8. Verification gate (controller-run Chrome-MCP after each deploy; crew self-checks the same list locally with a resized window)

For **each** width in {1680, 1180, 900, 625, 390(mobile emulation)} × state in {0 ships, synthetic 6 ships + 2 questions} × theme in {lcars, crt}:
1. `document.documentElement.scrollWidth === window.innerWidth` (no horizontal scroll).
2. No header overlap: `document.elementsFromPoint()` at the FLEET WALL eyebrow's centre contains no `.cmdbar` ancestor.
3. Rail: vertical leg at ≥ 901px; horizontal sticky band at ≤ 900px; SETTINGS + LOG OUT present exactly once on screen (rail in LCARS, cmdbar otherwise).
4. Empty state: the hero panel is visible at 0 ships, the docking command matches the deployed CLI, "DOCK A SHIP" focuses `#dockcode`; drill/inbox/roster show their designed empties, no `—`-only panels, no black void (every panel's height ≤ its content).
5. Populated: Inbox is within the first viewport at ≤ 1180px; cards full-width at ≤ 700px; footer one line.
6. P1: type into a `.qfree` box, wait 5 s (two polls), text intact + radio still checked; answer → ANSWERED state; kill the API → drill shows "data unavailable".
7. Screenshots saved to `reports/orchestrator/ux-review-2026-09-06/after-<width>-<state>-<theme>.png` for the operator's visual sign-off.

## 9. Five-lens review findings (2026-09-06 17:08 — Workflow wf_0f5d6ff2-d29: 5 lenses → 72 raw → 10 adversarially verified (0 refuted) + 41 unverified major + 21 minor → completeness critic; full JSON at `reports/orchestrator/ux-review-2026-09-06/review-result.json`)

### 9.1 VERIFIED (adversarial verify held; each cite re-read against the source)
| # | Sev | Finding | Fix (adds to / confirms the sections above) |
|---|---|---|---|
| V1 | critical | LCARS shell has zero narrow breakpoints; fixed 120px rail → 246px content on a 390px phone | §3.3 (confirms R2). Review's tiering (≤1100 shrink tokens, ≤900 band+single column, ≤700 phone) matches §3; keep `--rail-w` only in the ≥901 branch. |
| V2 | critical | Sweep is a fixed 56px grid row while `.cmdbar` wraps; `.cmdbar` keeps `z-index:50` so the escaped controls paint OVER the content | §3.1 (confirms R1). Use `grid-template-rows:minmax(var(--sweep-h),auto) 1fr auto`; add `row-gap:8px` so the header becomes an honest two-row block. |
| V3 | major | `.lc-grow{flex:1}` slab becomes the largest element on a phone | §3.3 hides it ≤900. Desktop decision stands (§3.3): keep `flex:1` — but ADD `max-height:40vh` as a safety cap so it can never dominate a short main. |
| V4 | major | Dock "endpoint" input is unconstrained → horizontal scroll of the whole main pane at narrow widths | **NEW P0:** `#dockpreview label{display:grid;gap:4px}` `#dockpreview input, form.dock input{width:100%;min-width:0;box-sizing:border-box}`. |
| V5 | major | `.fleet-wall` minmax(232px) exceeds the phone content box → cards overflow the moment one docks; `body[data-device=phone] main{padding:10px}` makes it worse under LCARS | §3.3 `≤700px .fleet-wall{grid-template-columns:1fr}` (confirms); make the padding rule not apply under LCARS. |
| V6 | major | `main.workspace{overflow:auto}` inside a `100vh` grid = nested scroll pane (no momentum scroll on touch, scrollbars inside a 246px column); `100vh` ≠ mobile toolbar | **NEW P0:** `min-height:100vh; min-height:100dvh` on the LCARS body; in the ≤900 block `[data-theme=lcars] main.workspace{overflow:visible}` so the PAGE scrolls (the sticky rail band then works as designed). |
| V7 | major | phone.mjs "phone mode" is dead code: only `deviceMode` is imported and its sole CSS effect is the 10px padding; `fleetLayout`/`xoWallPhone`/`phoneArmLabel` are never imported | §3 is CSS-only by design (no JS dependency). **P2:** delete the unused exports + tests or wire them; do not leave a "guarantee" (G-6 no-horizontal-scroll) that nothing enforces. |
| V8 | critical | Zero ships = black void; the plan itself required "Zero ships docked shows the DOCK screen with the two-sentence explanation of where a Docking Code comes from" (nostromo-flag-bridge-plan.md:352; gap logged in research/V3-completeness.md:116) | §4.1 (confirms R3). Use the plan's own two sentences for the provenance line: a Docking Code is minted in that ship's own XO terminal window (the DOCKING panel in the term sidebar); it carries the ship's address plus this console's credential, so only someone who can see that window can attach the ship. Render the hero `grid-column:1/-1` inside `#wall`. |
| V9 | major | Phantom ship: drill-in shows a hard-coded ONLINE dot over "—" with no ship | §4.2 (confirms). `#drilldot` default `dot dark`; title `SHIP · NONE SELECTED`; or hide the drill while the hero is up and point the rail SHIP pill at the hero. |
| V10 | major | Attention-first ordering is INERT: ranking.mjs reads `openQuestions` / `health.kind` / `summaryStale` but the API emits `open_questions` and plain strings → the wall sorts alphabetically; the only ⚑ ship sits last | **NEW P1:** map the API row to ranking.mjs's contract in renderFleet (`openQuestions: s.open_questions||0, health:{kind: dark→LinkLost, degraded→Degraded, else Online}, summaryStale: health==='degraded', summaryAgeMs`) — or normalise server-side in `fleet_snapshot` so there is ONE documented shape — then render the top band as labelled groups (NEEDS YOU · n / RUNNING · n / DARK · n). |

### 9.2 Controller spot-verified from source (17:10, w4 tree)
- **C1 confirmed (P0, one line):** `#dockpreview{…display:grid}` (index.html:199) defeats the `hidden` attribute → the endpoint preview box is ALWAYS visible (and is what overflows in V4). Fix: `#dockpreview[hidden]{display:none}` (or gate the grid on `:not([hidden])`).
- **C2 confirmed (P1):** the `● online` badge + `.link-dot` are hard-coded markup — nothing in app.js ever writes `#badge`. A dropped link freezes the dashboard while the header says ONLINE. Fix: derive it from poll success (LIVE / STALE 8 s / LINK LOST + "updated Ns ago"), wrap `poll()` in try/catch with backoff to ~15 s, an in-flight guard, immediate retry on `online`/`visibilitychange`, pause while hidden.
- **C3 confirmed (P1):** `api()` (app.js:24-31) has no error path: non-2xx is not checked, a network error throws out of every caller, a 404 JSON-parse failure returns null. Fix: return `{ok:false,status,error}` on non-2xx/throw; every caller renders the failure.
- **C4 confirmed (P1):** `confirmText` / `prepareSend` (questions.mjs:149-201) — the high-severity / standalone-GO confirm gate — are never referenced from app.js; a high-severity answer sends on one click. Fix: wire `confirmText` into the answer handler as an inline "CONFIRM" second press on the same button (no modal), only for `high` or GO-bearing answers.
- **C5 partially refuted:** "Global read-only does not disable the control bar" — it IS wired (app.js:83 body class, :298-304 `ctlpanel viewonly` at render). Residual: a live toggle may not re-render an already-built control bar until the next drill render — w4 to verify + fix in P1 (re-render `#drillcontrol` on settings change).
- **C6 plausible, unverified:** answered/withdrawn questions render as open answerable cards under a "0 open" badge (questions.mjs computes `answered-*`/`withdrawn` display states at :53-79; whether `questionCardHtml` uses them is unconfirmed). w4 verifies in P1 and renders the computed state (ANSWERED · via slack/terminal/console/flag · time; WITHDRAWN · XO resolved it).

### 9.3 Unverified majors worth carrying (dedup'd; each to be ground-truthed by the implementing crew before fixing)
Interaction/data: 404 from `/api/ships/:id` renders a phantom ship + retries forever (I3) · answer POST result discarded (§5.2) · dock success gives no confirmation, `#dockmsg` can only look like an error · disabled buttons styled identically to enabled (VERIFY/DOCK) · rail links have no current state / hash handling (§3.4) · settings modal has no focus management (focus never enters, page stays tabbable, not restored) · "Arm window" / "[FLAG] heartbeat" settings possibly dead (setArm IS committed at app.js:600; verify the arm timer reads it; find the heartbeat consumer or drop the row) · fleet wall + feeds rebuilt every 2 s (§5.1).
Empty/sparse: "NO PLAN LOADED" rendered as if it were the mission title while mission.mjs's NO_PLAN notice is computed and discarded · dark/stale cards show em-dashes with no age and no "last known" treatment · the drill-in auto-opens `ships[0]` (often the emptiest) and paints a 200px black terminal well when there are no panes · the ghost-note instruction points "below" at a panel that is in the right column at desktop.
Readability/a11y: focus ring 1.24:1 on the orange sweep (use `--on-accent` outline there) · `--text-ghost` fails AA everywhere (raise to ≥4.5:1 or stop using it for instructions) · touch targets 23–39px · no headings / landmarks / live regions · health + selection conveyed by colour alone (add the status pill text + `aria-pressed`) · `prefers-reduced-motion` only honoured via the settings checkbox.
LCARS fidelity (vs mockup): rail 4 unnumbered pills in 2 roles vs 6 numbered + SETTINGS/LOG OUT in 4 roles with a selected state · sweep lacks THEME·LCARS and ⚑ N INBOX pills · ship card lacks status pill, segmented DoD meter, `fresh` metric, 14px stripe · drill-in lacks the ROSTER · N NODES / BUS THROUGHPUT / TRAFFIC cascade + LIVE FEED tab + plum header · inbox lacks ANSWER ALL + filled header · footer lacks STARDATE + ● ONLINE · no monospace data face · ~6 shell metrics drift (sweep 52 vs 56, rail 112 vs 120, elbow 46 vs 44, cols 1.55 vs 1.62, wall minmax 258 vs 232).

### 9.4 Completeness critic — what all five lenses missed by construction
1. **Liveness is a lie** (C2) — derived status, backoff, pause-when-hidden.
2. **Answer is fire-and-forget** (§5.2 + C3/C4) — per-card result line, pending state, empty-answer block, confirm for high/GO.
3. **Populated console still opens on a blank shell**: the unidentified "—" ship ranks first and is auto-selected. Fix: auto-select the highest-attention IDENTIFIED ship (has label + crew panes, prefer open questions); render an unreported ship as `UNIDENTIFIED · <id6>` + "awaiting first XO report" in card, drill title and roster; designed no-panes well (no 200px black box).
4. **No undock**: a dead or mis-docked ship is permanent. Fix (server + UI): `DELETE /api/ships/:id` (control scope, audited) + "Undock / forget ship" behind a per-card ⋯ menu and in the drill header when dark, typed-callsign confirm, 5 s undo toast.
5. **New questions arrive silently** when the tab is hidden. Fix: mirror the open count into `document.title` `(2) NOSTROMO Flag Bridge` + favicon dot; `role=status aria-live=polite` region announcing only the count delta; opt-in Notification API toggle in Settings.
6. **Inbox is unbounded**: 25 questions bury DOCK and FLEET LINK. Fix: top 5 expanded + dense "+N more" strip (ship · sev · age · title) expanding in place; sticky sub-header with count + "high only" filter.
7. **Fonts are a render-blocking third-party request on a private-link ops console** (§6 P2 → promote): self-host Antonio + Inter woff2 under `/assets/fonts/` with `@font-face{font-display:swap}`, delete both Google links.
8. **Keyboard/AT users cannot work the console** (no headings, no modal focus management, focus destroyed by every poll) — §6 + 9.3.
9. **A ship going dark mid-session leaves a dead terminal** with no reconnect/timestamp: reconnect with backoff (1→2→5→15 s) while selected + visible; header "○ disconnected — last frame 41 s ago" + RECONNECT; dim the stale frame; tear down on hidden.
10. **Login is outside the theme + responsive contract; a session expiring mid-answer discards it.** Serve login.html from the same token block, set `data-theme` from a theme cookie/localStorage, `100dvh`, `width:min(320px,100%-32px)`; on 401 redirect to `/login?reason=expired&next=<path>` with "Session expired — sign in to continue", restore the route after login.

### 9.5 Design principles (adopted; extend §2)
- ONE dashboard, one scroll, no dead surface — width folds the chrome, never the fleet information.
- The console never lies about itself — every status glyph is derived from the last successful fetch, with an age stamp.
- Operator input is sacred — polling refreshes data, never the DOM the operator's hands are in; every submit ends in an explicit result.
- Every panel is designed for zero / one / many / broken.
- Density is the point, and density must survive reflow.
- Self-contained and reachable from anywhere the fleet is — fonts, login and every control ship in the binary.

### 9.6 REVISED implementation plan + crew allocation (supersedes §7's P-list)
| Phase | Scope | Crew | Collision note |
|---|---|---|---|
| **P0** (in flight) | §3 + §4 + V1–V6 + C1: responsive LCARS tiers, sweep row auto, interleaved column, rail band + SETTINGS/LOG OUT pills, 0-ships hero (plan's two sentences), drill/inbox/roster empties, single chip, dock input constraints, `#dockpreview[hidden]`, `100dvh` + page scroll ≤900, `.lc-grow` 40vh cap | **w4** | owns `index.html` + `app.js` |
| **P1 — stop lying, stop losing work** | keyed poll reconcile (§5.1); derived liveness badge + backoff + pause-hidden (C2); `api()` error contract (C3) + 404 phantom fix (I3); answer feedback/pending/answered/withdrawn states (§5.2, C6) + confirm for high/GO (C4); ranking-shape mapping (V10) + labelled attention groups; auto-select highest-attention identified ship + UNIDENTIFIED rendering + no-panes well; read-only live re-render (C5); rail current-section observer | **w4** (after P0 merges) | same two files — sequential, never parallel with P0 |
| **P1-server** | `DELETE /api/ships/:id` undock (control scope, audit row, typed-callsign confirm contract) · normalise `fleet_snapshot` to ONE documented ship shape (`open_questions`, `health` enum, `summary_age_ms`, `identified`) consumed by ranking.mjs · `/api/ships/:id` 404 → explicit `{ok:false,status:404}` JSON · 401 → `?reason=expired&next=` support on `/login` | **w2** | `flagbridge/src/server.rs` (+ tests) only; no viewer files |
| **P4-assets (can run now)** | self-host Antonio 400–700 + Inter 400–600 woff2 under `flagbridge/viewer/assets/fonts/` + `assets/fonts.css` with `@font-face{font-display:swap}` (the `<link>` swap in index.html lands in w4's P1 PR); theme + responsive `login.html` (token block, `data-theme` from cookie/localStorage, `100dvh`, session-expired message from `?reason=expired`) | **cso-w6** | new files + `login.html` only; do NOT touch index.html/app.js |
| **P2 — populated states + reach** | title/favicon badge + aria-live count delta; inbox cap 5 + "+N more" + high-only filter; dark/stale "last known · age" card treatment; NO_PLAN notice rendered; terminal reconnect/backoff + disconnected header; undock UI wiring (⋯ menu + drill header + undo toast) | w4 or cso-w6 after P1 | `app.js`/`index.html` — sequential |
| **P3 — a11y** | headings + landmarks + `inert` focus trap in Settings + focus restore; focus ring on orange (`--on-accent`); `--text-ghost` ≥4.5:1; 44px targets; status text not colour-only; `prefers-reduced-motion` media query | any free crew after P2 | `index.html`/`app.js` — sequential |
| **P4 — fidelity** | rail 6 numbered pills in 4 roles + selected state; sweep THEME/INBOX pills; card status pill + segmented DoD + `fresh` + 14px stripe; drill cascade (ROSTER/BUS/TRAFFIC + LIVE FEED tab); inbox ANSWER ALL + filled header; footer STARDATE + ● ONLINE; monospace data face; shell metrics to mockup values | after P3 | — |

Gate for every phase = §8 (controller Chrome-MCP at 1680/1180/900/625/390 × empty/populated × lcars/crt) + the phase's own checks (P1: typed draft survives two polls; badge flips to LINK LOST when the API is stopped; 404 shows the failure line; a high-severity answer needs the second CONFIRM press).
