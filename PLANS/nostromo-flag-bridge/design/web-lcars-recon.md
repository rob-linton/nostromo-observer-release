# Flag Bridge Web Console — LCARS theming recon (MASTER_PLAN OP-4)

**Author:** crew w6 · **Date:** 2026-09-06 · **Status:** RECON (read-only survey; no code changed)
**Lane:** the LCARS (Star Trek) theme for the **flagbridge web console** (OP-4 web half; the Flutter term XO/crew half is a separate lane).
**Grounded against:** `flagbridge/viewer/**` in this clone (`/home/reviewer/src/cso-w6`), read file-by-file; every `file:line` below was confirmed against source on 2026-09-06.

> **What OP-4 asks for (MASTER_PLAN §1a directive 4 + §5 OP-4):** *"the whole thing needs to look like a Star Trek LCARS console; KEEP green-screen phosphor as an option; add the theme to the flag bridge, ship bridge, XO and crew UXs."* DoD: **an LCARS theme selectable alongside CRT-green (+ light/dark) across the flagbridge web console AND the Flutter term, via ONE shared theme-token contract.** The validated fleet-console mockup is the **layout**; LCARS is the **skin**. Wire values `controller`/`worker` stay **FROZEN** (display-only rename to XO/Crew already lives in `app.js`).

---

## 1 · Where the theme is expressed today (current mechanism + file:line)

The console has a working **3-theme** system today (`crt` default, `light`, `dark`) built from four cooperating pieces. This is the seam LCARS extends.

### 1.1 The token contract (CSS custom properties)
`flagbridge/viewer/index.html` — an inline `<style>` block. The **entire** palette is eight CSS custom properties, defined once on `:root` (= the `crt` values) and overridden per non-default theme:

- `index.html:11` — `:root { color-scheme: dark; --bg --fg --accent --sub --panel --line --warn --err }` (the **crt** defaults; green-biased near-black)
- `index.html:12` — `body.theme-light { … same 8 tokens, light values }`
- `index.html:13` — `body.theme-dark { … same 8 tokens, slate values }`

**The 8-token vocabulary (all that exists today):** `--bg` (page ground), `--fg` (text), `--accent` (brand/edge), `--sub` (secondary/label text), `--panel` (lifted surface), `--line` (hairline rule), `--warn`, `--err`.

Every component rule downstream (`index.html:14`–`:90`) consumes **only** these tokens via `var(--…)` — cards, tiles, feeds, control panel, settings, questions, dock, phone overrides. That is the good news: the CSS is already token-driven, so a new theme is *mostly* a new token block.

### 1.2 The theme registry + validation (the model)
`flagbridge/viewer/assets/settings.mjs`:
- `settings.mjs:7` — `export const THEMES = ['crt', 'light', 'dark'];`  ← **the single source of truth for the selectable set**
- `settings.mjs:17` — `theme: 'crt'` (default in `defaultConsoleSettings()`)
- `settings.mjs:78-82` — `setTheme(theme)` rejects anything not in `THEMES` (`{ ok:false, reason:'unknown theme' }`)

### 1.3 The apply step (model → DOM)
`flagbridge/viewer/assets/app.js`:
- `app.js:78-84` — `applySettings()`: strips any existing `theme-*` class off `document.body`, then adds `theme-${THEMES.includes(c.theme) ? c.theme : 'crt'}`. Also toggles `reduced-motion` and `read-only` body classes.
- `app.js:495` + `app.js:510-513` — the SETTINGS dropdown is built by mapping over `THEMES`; changing it calls `settings.setTheme()` → `saveSettings()` → `applySettings()`. **Adding a value to `THEMES` automatically makes it appear in the picker and be selectable — no dropdown edit needed.**
- `app.js:757` — `applySettings()` runs on load; persisted to `localStorage` key `nostromo-flag-settings` (`app.js:61-76`).

### 1.4 The default marker
`index.html:93` — `<body class="theme-crt">` (initial paint before JS runs; `applySettings()` then reconciles from localStorage).

### 1.5 Tests that pin the mechanism (gate any change)
- `test/settings.test.mjs:13` — `assert.equal(c.theme, 'crt')` (default stays crt) → **adding `lcars` is safe.**
- `test/settings.test.mjs:53` — `assert.ok(THEMES.includes(s.console.theme))` → **safe; just requires the value be in `THEMES`.**
- `test/served_console.test.mjs:115` — asserts `/theme-\$\{/.test(app) || /theme-crt/.test(html)` → **this pins the `theme-*` CLASS convention.** If we migrate to a `[data-theme]` attribute (§2), this assertion must be updated in the same PR.

### 1.6 GAPS found (things NOT on the token contract today — LCARS won't reach them without a fix)
1. **`index.html:35`** — `#shipterm { … background:#000 }` is a **raw hex**, not a token. The live xterm.js terminal ground is hardcoded black.
2. **`index.html:50`** — `#ctlarm.armed { color:#9f9; border-color:#6f6 }` — the armed-CONTROL state uses **raw hex** greens, not `var(--ok)`/`var(--accent)`.
3. **`login.html:8,12,13`** — the login screen is a **separate HTML file with a fully hardcoded palette** (`#0b0f0b`, `#9f9`, `#0f140f`, `#2a3`, `#f77`) and **no token contract at all**. It imports none of the theme machinery. **LCARS (and light/dark) do not reach the login screen today.**
4. **`assets/colours.mjs:10-21`** — the per-ship `PALETTE` (Paul Tol colour-blind-safe hues, each with a text-twin name). **This is DATA, not chrome** — the ship *identity* hue. It must **stay** under LCARS: LCARS themes the *frame/chrome*, and the ship dot keeps a colour-blind-safe hue + mandatory callsign text twin (`colours.mjs:45-48`, `textTwin`). Do **not** fold ship hues into the theme token block.

---

## 2 · The `[data-theme]` token seam to add (shared contract)

### 2.1 Recommendation: migrate `body.theme-*` → `:root[data-theme="…"]`, and expand the token vocabulary
Two coupled moves, both belonging to the **first** PR (the shared token contract — see §4):

**(a) Selector move (small, matches the OP-4 framing).** Today the switch is a body *class* (`theme-crt`). OP-4 and the mockup both speak in terms of `[data-theme="lcars"]`. Migrate to an **attribute** on `<html>` (or `<body>`): `applySettings()` sets `document.documentElement.dataset.theme = c.theme` and the CSS uses `:root[data-theme="crt"] { … }`, `:root[data-theme="lcars"] { … }`, etc. Rationale: an attribute is the modern idiom, gives a clean per-theme selector, and reads naturally alongside `data-device` (already used at `index.html:87-90` / `app.js:543`). **Cost:** update `applySettings()` (`app.js:78-84`), the initial marker (`index.html:93` → `<body data-theme="crt">`), and the pin at `served_console.test.mjs:115`. Keep the `reduced-motion`/`read-only` body classes as-is (they're state, not theme).
> If the reviewer prefers minimal churn, the fallback is: **keep** the `theme-*` class convention and add `body.theme-lcars { … }`. That works with zero test churn, but does not match the `[data-theme]` framing and leaves a class/attribute split. Recommendation stands on the attribute migration; noted as a decision for the controller.

**(b) Vocabulary expansion (the load-bearing part).** The current 8 tokens cannot express either the validated mockup **or** LCARS (both need surface layers, a text-brightness ramp, distinct semantic status hues, radii, and font stacks). The validated mockup already defines the richer contract we should adopt as the canonical superset. Establish **one token vocabulary that every theme (crt/dark/light/lcars) populates**, so themes differ only in values, never in which tokens exist.

### 2.2 The proposed canonical token contract (superset — from the validated mockup, generalized)
Grouped; every theme MUST define all of them. Names mirror the mockup (`flag-bridge-console-mockup.html:15-44`) so the design spec and the code share one vocabulary.

| Group | Tokens | Meaning | Today's equivalent |
|---|---|---|---|
| **Ground/surfaces** | `--ground`, `--panel`, `--panel-2`, `--panel-3` | page bg → nested surfaces → input/terminal ground | `--bg`, `--panel` (only 2) |
| **Rules/edges** | `--rule`, `--rule-bright`, `--edge-glow` | hairline → lifted edge → selected edge | `--line` (only 1) |
| **Text ramp** | `--phos`, `--phos-bright`, `--phos-dim`, `--phos-faint` | body → heading → label → ghost | `--fg`, `--sub` (only 2) |
| **Brand** | `--accent` | brand accent / focus ring | `--accent` |
| **Semantic status** | `--ok`, `--warn`, `--crit`, `--dark` (+ soft fills `--ok-soft`, `--amber-soft`, `--crit-soft`) | online/stale/critical/offline status hues | `--warn`, `--err` (only 2) |
| **Depth/type** | `--shadow`, `--glow`, `--font`, `--pixel`/display-font | elevation, glow, body mono, display face | none (font is hardcoded `index.html:14`) |
| **Shape (NEW, LCARS-critical)** | `--radius`, `--radius-lg`, `--rail-w` | corner radii + LCARS elbow-rail width | none |

**Back-compat during the migration:** keep the old names as aliases (`--bg: var(--ground)`, `--fg: var(--phos)`, `--sub: var(--phos-dim)`, `--line: var(--rule)`) so no component rule breaks in the same PR; retire aliases in a later cleanup once all rules reference the new names. This makes PR-1 a **zero-visual-change** refactor.

### 2.3 How LCARS then slots in
Once the contract exists, LCARS is: `THEMES += 'lcars'` (`settings.mjs:7`) + one `:root[data-theme="lcars"] { …all tokens… }` block + a **small `[data-theme="lcars"]`-scoped structural layer** for the shapes the token values alone can't express (§3). CRT-green stays the default (`theme:'crt'`) and remains fully selectable — DoD satisfied. No DOM changes for the colour/type skin; the structural layer is pseudo-elements + radii scoped to the LCARS attribute only, so crt/light/dark are untouched.

### 2.4 Cross-surface note (the "ONE shared token contract" in the DoD)
The Flutter term expresses colour in Dart, not CSS: `term/lib/main.dart:359` `const _termTheme = TerminalTheme(…)` and `main.dart:413` `ThemeData.dark(...)`. "One shared contract" therefore means **the token NAMES + VALUES are authored once (this doc's §2.2 table as the source), then expressed in each surface's idiom** — CSS custom properties on the web, a Dart token map/`ThemeExtension` on the term. The web PR-1 should emit the canonical token values in a form the term lane can consume (a committed `theme-tokens.json`/`.md` under this design dir, or inline in this doc's §2.2). The term lane owns the Dart side; this recon fixes the vocabulary both share.

---

## 3 · Region → LCARS-component map

The served console's regions (DOM ids in `index.html`, rendered by `app.js`) mapped to their LCARS treatment. LCARS = black ground, flat blocks of muted-saturated colour (apricot/gold/lilac/ice-blue/salmon), large rounded "elbow" frames, rounded pill controls, right-aligned numerics, a condensed display face. The mockup's two-column workspace (`flag-bridge-console-mockup.html:122-127`) is the target layout; LCARS reskins it.

| Region (served DOM) | Rendered by | Mockup analogue | LCARS component |
|---|---|---|---|
| **Command bar** — `<header>` `index.html:94-99` (wordmark, `#badge`, ⚙ SETTINGS, log out) | static + `app.js:94` badge | `.cmdbar` mockup:84-114 | LCARS **top sweep**: full-width header bar in accent colour terminating in a rounded end-cap elbow; wordmark in the condensed display face; fleet chips as pill counters; theme/settings/logout as LCARS pill buttons (rounded-left). |
| **XO WALL / fleet** — `#fleetview` + `#wall` `index.html:104-107`; tiles `app.js:107-124` | `renderFleet()`, `wall.mjs` grid | `.fleet-wall`/`.ship` mockup:133-167 | LCARS **data cascade**: each ship a rounded-rectangle cell; the per-ship hue stays the colour-blind-safe `colours.mjs` value on a left rail/dot (identity ≠ chrome); status via `--ok/--warn/--crit/--dark`; plan-state as an LCARS pill; DoD as a segmented bar. Grid unchanged; corners + rail = LCARS. |
| **Drill-in** — `#drillview` and children `index.html:114-135`: `#drillmission`, `#drillcrew`, `#drillship` (xterm), `#drillcontrol`, `#drillactivity`, `#drillbus`, `#drillq` | `drillIn()` `app.js:138-225`, `buildShipView` `:441`, `buildControlPanel` `:232` | `.panel`/`.panel-h`/`.panel-b`, `.crew`, `.term`, `.control-bar`, `.feeds` mockup:169-246 | LCARS **elbow-framed panel**: a left vertical rail of stacked coloured cells (section nav: MISSION / CREW / TERMINAL / CONTROL / FEEDS) joined to the content via the classic quarter-circle elbow. Panel header = accent block with right-aligned numerics (DoD, steps, freshness). Terminal keeps a near-black ground (`--panel-3`) so xterm colours read. CONTROL "arm" button = amber LCARS pill; SEND = accent pill. |
| **Questions inbox** — `#qlist` (fleet-wide) `index.html:136`; per-ship `#drillq` | `renderQuestions()` `app.js:593-636`, card `questionCardHtml()` `:566-591`, model `questions.mjs` (#308 rich UX) | `.qcard`/`.opts`/`.opt.rec`/`.elsebox` mockup:213-246 | LCARS **comm-log cards**: rounded card with a coloured top/left rail (severity → `--crit` for high). The #308 rich UX maps cleanly: context paragraph (`.qcontext`) = readable body; radio options (`.qopt`) = LCARS selectable rows; the recommended badge (`.rec`, `app.js:576`) = accent pill "RECOMMENDED"; "Something else…" (`.qelse`, dashed) = LCARS free-text cell; SEND = accent pill. Backward-compat bare free-text (`app.js:587-588`) still themes fine. |
| **DOCK** — `#dockform`/`#dockpreview` `index.html:137-155` | `DockFlow` `app.js:654-741` | `.dock` panel mockup:248-256 | LCARS **input console**: framed panel, labels in the label ramp (`--phos-dim`), inputs on `--panel-3`; VERIFY = dashed LCARS cell; the decoded scope/pin preview = an `--ok-soft` confirmation block; DOCK = accent pill. |
| **Roster / bus** (mockup right column) | (mockup only today; served folds bus into `#drillbus`) | `.roster`/`.buslog` mockup:258-265 | LCARS **status column**: stacked roster rows with status dots; the `nb1|…` bus log in the mono `--font` inside a framed cell. |
| **SETTINGS** — `#settingsview`/`#settingsbody` `index.html:108-113` | `buildSettingsPanel()` `app.js:492-537` | `⚙ Settings` pill mockup:288 | LCARS framed panel; the **theme `<select>`** (`app.js:495-497`) now lists four options incl. `lcars`; rows on `--panel-2`. |
| **Login** — `login.html` | inline | (not in mockup) | **GAP §1.6.3** — currently un-themed. LCARS should reach it (a small LCARS splash), which requires putting login on the token contract first. |
| **CRT overlays** — mockup `body::before`/`::after` scanlines+vignette mockup:56-71 | (not in served console yet) | — | Scanline/vignette overlay is a **crt-only** decoration gated behind `@media (prefers-reduced-motion)` + the `reducedMotion` setting (`app.js:82`); it should be scoped to `[data-theme="crt"]` so it does NOT bleed into LCARS. Noted so the token PR reserves the hook. |

**Invariants that must survive the reskin:** per-ship colour-blind-safe hues + text twins (`colours.mjs`); `roleDisplay()` XO/Crew display mapping with frozen `controller`/`worker` wire values (`app.js:127`); reduced-motion honoring (`app.js:82`, `index.html:58`); phone single-column no-horizontal-scroll (`phone.mjs`, `index.html:86-90`); the arm-to-type gate and XO-confirm (`app.js`), which are behaviour, not theme.

---

## 4 · Effort / PR breakdown (shared token contract FIRST)

Sequenced so the **shared token contract is a standalone, zero-visual-change foundation** that both the LCARS-web build and the Flutter-term lane consume — collision-safe by construction (the term lane never edits `flagbridge/viewer`).

### PR-1 — Shared token contract + `[data-theme]` seam  ·  *FOUNDATION, do first*  ·  ~M (no visual change)
- Expand the token vocabulary to the §2.2 superset on `:root[data-theme="crt"]`; keep old names as aliases (§2.2 back-compat).
- Migrate `applySettings()` (`app.js:78-84`) from `body.theme-*` class to `:root`/`<body>` `data-theme` attribute; update the initial marker (`index.html:93`) and the pin (`served_console.test.mjs:115`).
- Re-express `dark` + `light` against the new vocabulary with **pixel parity** (screenshot before/after).
- Tokenize the two stray raw hexes (`index.html:35` `#000` → `--panel-3`; `index.html:50` `#9f9/#6f6` → `--ok`/`--accent`).
- Put **login.html** on the token contract (import/inline the `:root[data-theme]` block; drop hardcoded hex) so every theme reaches login.
- Emit the canonical token values as a committed artifact for the term lane (`theme-tokens.json` beside this doc, or §2.2 is the source).
- **Tests/gates:** `node --test` viewer suite green; `settings.test.mjs` pins unchanged (default still `crt`); `served_console.test.mjs` updated for the attribute; add a **non-vacuous** guard test — "component CSS rules reference no raw hex outside the `:root[data-theme]` blocks and `colours.mjs`" (assert it scanned ≥1 rule so it can't pass vacuously).
- **Why first:** it is the seam. LCARS and the Flutter term both depend on the vocabulary; landing it alone keeps trees coherent and lets the two build lanes proceed in parallel without touching each other's files.

### PR-2 — LCARS theme: token block + structural skin  ·  ~M-L
- `THEMES += 'lcars'` (`settings.mjs:7`) — auto-appears in the picker (`app.js:495`).
- Add `:root[data-theme="lcars"] { …all §2.2 tokens… }` with LCARS values (black ground; apricot/gold/lilac/ice-blue/salmon chrome; large `--radius`).
- **Vendor the LCARS display font into `/assets/`** — do NOT fetch from Google Fonts. (The mockup pulls `fonts.googleapis.com` at `mockup:7-9`; the served console is a localhost/WireGuard daemon and must not make external requests — offline + privacy + CSP. Ship an LCARS-appropriate condensed face, e.g. an Antonio/"Swiss"-style OFL font, locally with a system-sans fallback.)
- Add a `[data-theme="lcars"]`-scoped structural CSS layer for the elbow rail + pill affordances (pseudo-elements + radii only; **no DOM changes**; crt/light/dark untouched).
- Scope the crt scanline/vignette overlay to `[data-theme="crt"]` so it does not bleed into LCARS.
- Reduced-motion + phone parity for LCARS (`prefers-reduced-motion`, `data-device="phone"`).
- **Tests/gates:** `THEMES.includes('lcars')`; render smoke that LCARS selects + persists; visual check all four themes legible.

### PR-3 — Region-by-region LCARS fidelity + verification  ·  ~L
- Bring each region (§3 map) up to LCARS fidelity against the mockup layout: command-bar sweep, fleet-wall cascade, drill-in elbow frame, inbox comm-log cards, dock console, roster/bus column.
- **Verification (both-halves, cheap):** node `--test` for the render model; capture a small deliberate set of **beauty screenshots** of all four themes across the key screens (fleet, drill-in, inbox, dock, login) for the operator's mockup-approval gate; confirm every region renders red-error-free in each theme.
- Ship the operator's DoD: [private quotation omitted]

### Open dependency to surface to the controller/operator (not mine to decide)
**Layout vs skin.** MASTER_PLAN calls the mockup "the layout" and LCARS "the skin," but the **served console today is single-column** (`index.html:17` `grid-template-columns:1fr`, stacked sections) while the **mockup is a two-column command-bar workspace** (`mockup:122-127`). Two readings:
- **(A)** A separate effort adopts the mockup's two-column/command-bar DOM first; my LCARS skin targets that new layout.
- **(B)** LCARS reskins the current single-column layout as-is.
The **token contract (PR-1) is identical either way**, so PR-1 is safe to start now regardless. But whether the console restructures to the mockup layout — and who owns that — should be confirmed before PR-3. Recommend PR-1 proceed immediately; confirm the layout question before PR-2/PR-3 fidelity work.

---

## 5 · One-paragraph summary for the controller
The console already has a clean, token-driven 3-theme system: `THEMES` in `settings.mjs:7`, `applySettings()` swapping a `theme-*` body class in `app.js:78-84`, and an 8-token CSS-custom-property contract on `:root`/`body.theme-*` in `index.html:11-13`. Adding LCARS is low-risk **provided** we do the foundation first: expand the 8-token vocabulary to the validated mockup's ~25-token superset, migrate the class switch to a `[data-theme]` attribute, put the two stray raw hexes and the un-themed `login.html` on the contract, and publish the token values for the Flutter-term lane to consume — all as a zero-visual-change PR-1. LCARS is then PR-2 (a token block + a small LCARS-scoped structural layer + a locally-vendored condensed font, never Google Fonts) and PR-3 (region fidelity + beauty-screenshot verification). CRT-green stays the default and fully selectable. Per-ship colour-blind-safe hues (`colours.mjs`) and the frozen `controller`/`worker` wire values are untouched. One question for the operator: does the served console restructure to the mockup's two-column layout (and who owns it), or does LCARS reskin the current single-column layout — PR-1 is safe either way.
