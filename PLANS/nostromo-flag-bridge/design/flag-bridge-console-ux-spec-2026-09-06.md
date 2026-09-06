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

## 9. Five-lens review findings (appended when the review returns)

_(pending — responsive · empty-state · LCARS fidelity · interaction · readability; adversarially verified; completeness critic)_
