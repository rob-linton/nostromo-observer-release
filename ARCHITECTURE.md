# NOSTROMO Flag Bridge — architecture

The **Flag Bridge** is a fleet console that watches and (with authorization) drives
N independent NOSTROMO harnesses — each an XO (`role=controller`) session driving
its Crew (`role=worker`) panes on its own box — from one browser, reached by pasting
a **Docking Code**. An optional **Flag XO** AI tier reads the fleet and posts
advisories. It layers on top of the existing NOSTROMO v3 stack (broker / term /
observerd) without changing it.

> **Naming (display vs wire).** `XO` (a harness's controller), `Crew` (its workers),
> `Flag Bridge` (the console), `Flag XO` (the fleet AI tier), `Docking Code` and
> `Mission` are **display names only**. The serialized **wire roles stay
> `controller` / `worker` everywhere** — serde, `?role=`, `role_filter`,
> `allow_controller`, guard-reason strings, env values, `layouts.json`, audit/bus
> JSONL (the Rust serde pin `broker/src/registry.rs::role_wire_pin` and the Dart
> register-body test are the tripwire). This doc uses the display names in prose
> and the wire values in code/commands.

> **What this describes (2026-09-06).** `origin/main` at **`source-revision-0398`** — #322–#333
> (unified dashboard, responsive LCARS tiers + designed empty states, self-hosted
> fonts, liveness / keyed reconcile / attention ranking, the a11y and multi-width
> gates, the LCARS login) **plus #327** (one documented ship shape, the JSON error
> contract, `DELETE /api/ships/:id` undock, login `next=`/`reason=expired` routing).
> Every claim names the file/selector/test that carries it. One thing is described as
> **LANDING**: the **LCARS-by-default console theme** (w4's in-flight branch) — on
> `main` the console defaults to `crt`; only the login page defaults to LCARS (#333).
> Whether reviewnode's `:8930` is *serving* this tree is a separate question that
> `DEPLOY.md` §5 answers by hashing the served bytes — do not infer it from here.

## Topology (reviewnode + WireGuard)

Grounded in MASTER_PLAN §9.4.1 ("One picture"):

```
 laptop / phone (Captain)                         WireGuard 192.0.2.47/24
 ┌────────────────────────┐  HTTPS + cookie   ┌───────────────────────────────────────────┐
 │ browser: FLAG BRIDGE   │◀────────────────▶│ nostromo-flagbridge :8930  (login `flag`)   │
 │ fleet wall · xterm.js  │                  │ fleet model · N HarnessAdapters · inbox     │
 └────────────────────────┘                  │ audit · own TLS · MCP for the Flag XO       │
                                             └──┬─────────┬─────────┬───────────┬─────────┘
                       pinned TLS + nkc1_ bearer │         │         │           │ loopback MCP (verbs + read-only)
                       (one per ship, dial-in)   ▼         ▼         ▼           ▼
   Ship DALLAS  operator2@reviewnode            Ship RIPLEY   Ship on mirror   ┌───────────────────────┐
 ┌────────────────────────────────────┐                   server …        │ Flag XO (login flagxo) │
 │ nostromo-bridge 192.0.2.101:892N TLS │  ← peer auth, scopes,             │ nostromo-flagxo drives │
 │   stateless auth/fan-out shell     │     /api/identity /api/summary    │ a headless stream-json │
 │ nostromo-broker 127.0.0.1:891N     │  ← loopback: /identity /summary   │ claude in ~/nostromo-flag│
 │   ~/.observer-term/{token,         │     /pairing/* /bridge/announce   └──────────┬────────────┘
 │     pairing.json, console-identity}│                                              │ 🚩 verbs via Slack
 │ nostromo-term × N · XO pane        │  ← DOCKING panel mints the code              ▼  -plan / -ask
 └────────────────────────────────────┘                                    each ship's /tick polls
```

Everything runs on **reviewnode** (MASTER_PLAN §5 line 6): the console and the Flag XO
are separate logins, memory-capped and PSI-gated; the laptop was rejected.

> **Console login is `flag`.** The shipped unit runs the console as **`User=flag`**,
> `WorkingDirectory=/home/reviewer`, `EnvironmentFile=-/home/reviewer/.nostromo-flag/env`
> (`flagbridge/systemd/nostromo-flagbridge.service:13-15`, renamed from `flagbridge`
> in #277) — the same name MASTER_PLAN §5/§9.4.1 use. reviewnode's live unit is identical
> to the tree's. The Flag XO login is **`flagxo`** (`nostromo-flagxo.service:14`).

## The three placements (MASTER_PLAN §9.4.1)

1. **The console dials each ship's `nostromo-bridge`, never its broker.** The broker's
   Host allowlist admits only `127.0.0.1`/`localhost` (`broker/src/auth.rs`) and
   `SECURITY.md` forbids exposing it, so the network-facing surface is the bridge
   (already a one-broker-to-many-browsers fan-out, `bridge/src/fanout.rs`). Dial-in is
   adopted with the mitigation that every console credential is scope-limited, stored
   only as `sha256(cred)` on the ship, bound to a control window, and revocable there.
2. **All federation state lives in the broker; the bridge is stateless** (§5 line 360).
   Pairing records, the ship's TLS identity key, the announced address, and the Mission
   summary are broker-owned and served over loopback (`GET /identity`, `/summary`,
   `/pairing/*`, `POST /bridge/announce` — `broker/src/routes.rs`). Retiring the bridge
   later (v3 folds it into `fleetd`) loses only pass-through, not pairing.
3. **The security-critical middle layer is the `console-auth` crate** — scopes,
   fail-closed peer cache, typed bodies, byte whitelist, control-window + origin
   stamping (`console-auth/` — pure logic, no async/HTTP; the bridge supplies the
   transport today and `fleetd` later).

## The console daemon — `nostromo-flagbridge` (:8930)

One Rust binary (`flagbridge/`, `[[bin]] name = "nostromo-flagbridge"`), bound to
`FLAGBRIDGE_BIND` (default `127.0.0.1:8930`, `flagbridge/src/server.rs:98`). The whole
viewer (`flagbridge/viewer/`) is **embedded in the binary** (`rust-embed`,
`server.rs:59-61` `#[folder = "viewer/"]`), so a viewer change ships as a rebuild +
restart. It serves two audiences on the same port:

- **The human viewer** (browser, cookie-session-gated). Router
  (`flagbridge/src/server.rs::app`, `:927`): public `/healthz`, `GET|POST /login`, `/logout`,
  `/assets/*`; session-gated `/`, `GET /api/fleet`, `GET|DELETE /api/ships/:id`,
  `GET /api/ships/:id/ws`, `GET /api/ships/:id/scrollback`, `POST /api/ships/:id/input`,
  `POST /api/ships/:id/control`, `GET /api/questions`, `POST /api/questions/:id/answer`,
  `POST /api/dock`. The session password is `FLAGBRIDGE_PASS` (a one-time password is
  logged at startup if unset — `flagbridge/startup.sh:23-25`). The session cookie
  (`nostromo_flag_session`, `:856`) is HMAC-signed with a **random per-process secret**
  (`Auth::new`, `:864`), so a restart logs every browser out — and lands them on the
  login-expired routing below. The per-ship routes, their error contract, the ship
  shape and the login routing are specified in "Console API contracts" below.
- **The Flag XO**, over a **loopback `/mcp`** endpoint guarded by a **constant-time
  bearer check** (`FLAGBRIDGE_MCP_TOKEN`; `flagbridge/src/server.rs::require_mcp_bearer`).
  This is NOT cookie-gated — the `flagxo` session presents the token from its
  `.mcp.json` instead.

### Console API contracts (P1-server; console UX spec §9.1 V10, §9.2 C3, §9.4 items 3/4/10)

**One ship shape.** `GET /api/fleet` returns `{"ships":[<ship>, …]}` and
`GET /api/ships/:id` returns the same `<ship>` object plus the drill-in extras
(`scope`, `crew_panes`, `summary`, `activity`, …). Every field below is **always
present** on every ship — `null` where documented, never absent — so the viewer never
feature-detects a key. Built by ONE server-side function, `FleetManager::ship_card`
(`flagbridge/src/server.rs`), that both `fleet_snapshot` and `ship_detail` use — the
drill-in is a strict superset of the card; the tests in
`flagbridge/tests/p1_server.rs` assert the field list against the live shape of BOTH
routes.

```json
{
  "instance_id": "iid-RIPLEY-01",
  "endpoint": "192.0.2.190:8921",
  "nickname": "RIPLEY",
  "callsign": "RIPLEY",
  "label": "RIPLEY",
  "login_host": "operator2@reviewnode",
  "health": "online",
  "xo": "idle",
  "identified": true,
  "summary_age_ms": 4210,
  "plan": { "name": "NOSTROMO Flag Bridge", "state": "IN_FLIGHT", "loaded": true, "summary": "…" },
  "dod":   [ { "id": "d1", "text": "…", "done": false } ],
  "steps": [ { "id": "s1", "text": "…", "state": "IN_FLIGHT" } ],
  "crew": 2,
  "open_questions": 0
}
```

| field | type | meaning |
|---|---|---|
| `instance_id` | string \| null | the ship's broker `instance_id` (the `:id` of every per-ship route) |
| `endpoint` | string | the `host:port` the console dialled |
| `nickname` | string \| null | the operator's local nickname (from the dock) |
| `callsign` | string \| null | the ship's own callsign (from `/api/identity`) |
| `label` | string \| null | the display name: `callsign`, else `nickname`, else `null` |
| `login_host` | string \| null | `login@hostname` from the ship identity |
| `health` | enum string | **`online` \| `degraded` \| `link-lost` \| `unpaired`** (`model.rs::Health` via `health_str`) |
| `xo` | enum string | `off` \| `busy` \| `idle` \| `stalled` \| `hung` \| `parked` \| `operator` \| `plan-done` (`xo_str`; `plan-done` = idle at the prompt with the Mission `plan.state` `COMPLETE`, the DIRECTIVE #0 stop) |
| `identified` | bool | `label` is set **and** the ship has reported (a crew roster or a Mission summary) — a docked-but-silent ship is `false` |
| `summary_age_ms` | int \| null | `now − summary.generated_at`, clamped at 0; `null` when the ship has never reported a summary |
| `plan` | object \| null | `{name,state,loaded,summary}` from the Mission summary; `null` until reported |
| `dod`, `steps` | array \| null | the DoD / steps blocks parsed from the summary's plan (#322); `null` until reported |
| `crew` | int | number of panes in the roster |
| `open_questions` | int | open Fleet-Inbox questions for this ship |

**Error contract (every `/api/*` route).** A non-2xx is **always** a JSON body
`{"ok":false,"status":<code>,"error":"<msg>"}` — never HTML, never empty. Handlers
author it with `server.rs::json_err`, and the `jsonify_api_errors` middleware enforces
it **mechanically** for anything else on `/api/*` (an axum extractor rejection — bad or
missing JSON body, wrong content-type, bad query — a 405, an unmatched `/api/…` path).
An unknown / undocked `:id` is **`404 "unknown ship"`** on every per-ship route (`GET`,
`DELETE`, `/ws` upgrade, `/scrollback`, `/input`, `/control`, and an answer to a
question whose ship is gone); a view-scope refusal is `403 "view-scope: …"`;
`xo-confirm-required` and an unknown/expired question stay `400`; a proxy fault on a
docked ship and a failed `POST /api/dock` are `502`; no session is `401 "unauthorized"`
(with `"reason":"expired"` when a session cookie was presented but no longer verifies).

**`DELETE /api/ships/:id` — undock.** Control (or XO) scope only — the same gate as
`/control` — `403` for a view console. Drops the ship's live registration (aborts its
stream + health-poll tasks, removes it from `fleet_snapshot`, drops its open Fleet-Inbox
questions — nothing could ever answer or resolve them once its stream is gone), appends an audit row
`{"kind":"undock","origin_label":"<who>","pane":"<ship id>","ship_label":"<label>"}` to
`<dir>/audit/audit-YYYY-MM-DD.jsonl`, returns `{"ok":true}`. A second call is the
idempotent `404`. **No on-disk evidence is removed** — only the registration.

**Login-expired routing (`require_session`).** Without a valid session: an `/api/*`
request gets the JSON `401` (plus `"reason":"expired"` when a cookie was presented); a
page request is redirected (303) to `/login?next=<percent-encoded original path+query>`,
with **`&reason=expired`** only when a session cookie *was* presented but no longer
verifies (the tell that the login expired rather than never happened).

**`next` is server-vetted at both ends, so the login page can never be an open
redirect.** `sanitize_next` honours only a same-origin relative path (must start with a
single `/`; `//`, `/\`, any scheme, a backslash or a control character → `/`).
(1) `GET /login?next=<x>` refuses an unvetted `x` by bouncing to a clean `/login`
(keeping `reason=expired`), so the page's own `next` handling — and the browser's
tab/newline-stripping URL parser behind it — only ever sees a value the server already
accepted; (2) `POST /login {"password","next"?}` answers `{"ok":true,"next":"<sanitised>"}`
for a client that posts `next` and follows the response (the login.html half).

**TLS (`flagbridge/src/tls.rs`).** Two halves, both `ring`-backed (matching
broker/bridge):
- **Console browser-facing identity** (`load_or_generate_identity`, #281): a private
  **CA + browser-valid leaf chain** — `console-ca.crt` (`CN=nostromo-flag-ca`, the
  Flag XO's `NODE_EXTRA_CA_CERTS` trust anchor; Node needs a CA, not a leaf) and a
  served fullchain `console.crt` (leaf `CN=nostromo-flag`, SANs `nostromo-flag` /
  `localhost` / `127.0.0.1` / `::1`, `CA:FALSE`, EKU serverAuth, 397-day validity so
  Chrome offers a proceed link) + `console.key` (0600), under `FLAGBRIDGE_DIR`.
  Generated **once**, reloaded on every start (never rotated by a restart — `DEPLOY.md`
  §6). The console pin is `sha256(leaf SPKI)[:12]` (24 hex chars).
  `FLAGBRIDGE_TLS=0` is a plaintext-loopback escape hatch (`flagbridge/startup.sh:26`).
- **Ship-side pinned-cert client** (`pinned_client_config`): the console dials each
  ship's bridge over `wss`/`https` with a verifier that checks
  `sha256(served-SPKI)[:pin.len()] == pin` — the Docking Code pin (SSH-style TOFU: the
  pin IS the trust anchor; a mismatch fails the handshake **before** any HTTP request,
  so the credential never leaves). Paired with the `nkc1_` bearer per ship.

**Console layout in the fleet model.** `FleetManager` holds N `HarnessAdapter`s
(`flagbridge/src/{fleet,adapter,bridge_adapter}.rs`), the Fleet Inbox
(`flagbridge/src/inbox.rs`), the digest (`flagbridge/src/digest.rs`), the model
(`flagbridge/src/model.rs`), the hash-chained audit (`flagbridge/src/audit.rs`), the
Docking-Code pin logic (`flagbridge/src/pin.rs`), the wire glue
(`flagbridge/src/wire.rs`), a bounded per-ship activity/traffic tail for the drill-in
feed (`flagbridge/src/activity.rs`) and a per-pane live output buffer fanned out to
the browser terminal (`flagbridge/src/screen.rs`) — both console-only telemetry over
the frozen `flag-wire v1` `snap`/`out`/`bus` events, no wire change. The console never
stores a ship's broker bearer, `BRIDGE_PASS`, ship TLS key, or Slack token — only its
own credentials + `nkc1_` per ship (`SECURITY.md`).

## The console viewer (browser UI) — what `main` serves

`flagbridge/viewer/{index.html,login.html,assets/*}`, plain HTML + CSS + ES modules
(no framework, no build step, **no third-party request**). Every claim here names the
selector / module / test that carries it.

**One unified full-bleed dashboard (#322).** `index.html` is one page,
`main.workspace` (`main.workspace{grid-template-columns:...}`): the FLEET WALL
(`#fleetview` → `#wall`), the inline SHIP drill-in (`#drillview`, with the live
xterm.js pane terminal over `/api/ships/:id/ws`), the FLEET INBOX aside
(`#questionsview` → `#qlist`), DOCK (`#dockview`, `#dockcode` → `#dockpreview` →
`#dockbtn` VERIFY/DOCK) and the FLEET LINK roster (`#rosterview`), with SETTINGS as a
dismissable modal (`#settingsview`, `role=dialog aria-modal`). Guarded by
`viewer/test/served_console.test.mjs` (46 tests: the mockup layout actually mounted,
every module wired — the "merged-but-unwired" defect class).

**Themes.** Four skins on one `[data-theme]` token seam
(`assets/settings.mjs` `THEMES = ['lcars','crt','light','dark']`, persisted in
`localStorage` `nostromo-flag-settings`). **The console's default is `lcars`** —
`index.html` opens with `data-theme="lcars"` so there is no CRT flash before a persisted
choice applies, `defaultConsoleSettings` returns `theme: 'lcars'`, and `applySettings`
falls back to it for an unknown value; `crt`/`light`/`dark` stay selectable in SETTINGS and
a persisted choice always wins. The **login page** defaults to LCARS too (`login.html`,
#333) and honours the persisted console choice.

**Responsive LCARS tiers + designed empty states (#325, spec §3–§4).** Measured in
CSS px from `index.html`:

| Tier | Width | What changes (`index.html`) |
|---|---|---|
| Desktop | ≥ 1181 | two columns `1.62fr 1fr`; LCARS rail 120 · elbow 44 · sweep ≥ 56 · foot 40; brand shown |
| Compact | 901 – 1180 | `@media (max-width:1180px)`: one **interleaved** column (`.col{display:contents}`) Wall → Inbox → Ship → Dock → Fleet Link, theme-independent; LCARS `@media (min-width:901px) and (max-width:1180px)` (`:296`): rail 96 · elbow 32 · 12 px pills · brand hidden |
| Narrow | ≤ 900 | `@media (max-width:900px)`: LCARS body becomes `sweep / rail / main / foot`; the rail is a **sticky horizontal pill band** (caps/grow/brand hidden, `.ix` hidden), every control ≥ 44 px, page scroll (no nested pane); with open questions the Inbox precedes the wall (`body.has-questions #questionsview{order:0}`) |
| Phone | ≤ 700 | `@media (max-width:700px)`: chip labels + tier badge hidden, wall one column, 10 px padding, **12 px text floor**, the sweep's `● ONLINE` collapses to its dot |

The LCARS rail is `<nav id="lcars-rail" aria-label="Sections">` with six
pills — `FLEET 01 · INBOX 02 · SHIP 03 · DOCK 04 · SETTINGS 88 · LOG OUT 99`
(`#railsettings`, `#raillogout`; the sweep's own SETTINGS/LOG OUT are hidden under
LCARS, `.cmdbar #settingsbtn{display:none}`). Zero ships renders a first-run hero inside `#wall` (`.wall-empty`:
eyebrow · lede · the three steps · `bin/nostromo-dock.sh mint` + copy · ⚓ DOCK A
SHIP), a single `NO SHIPS DOCKED` chip, `SHIP · NONE SELECTED`, one empty-inbox line
and an empty roster — never a "—"-only panel. `@media (prefers-reduced-motion:reduce)`
is honoured in CSS (`prefers-reduced-motion:reduce`).

**Self-hosted fonts (#326).** `assets/fonts.css` declares Antonio 400/500/600/700 and
Inter 400/500/600 from `assets/fonts/{antonio-latin,inter-latin}.woff2` (variable
files; `fonts/SOURCES.md` records source URLs, byte sizes, sha256 and the OFL texts).
Embedded in the binary, so the console makes no Google Fonts request. Guarded by
`viewer/test/served_login.test.mjs` (10 tests).

**Liveness, reconcile, feedback, ranking (#330 / #331; `assets/app.js`).**
- **Derived liveness badge** (`renderLink`): the sweep's `#linkpill` /
  `#badge` read `LIVE · updated Ns ago`, `STALE · updated Ns ago` once the last good
  poll is ≥ 8 s old (`STALE_AFTER_S`), or `LINK LOST · last Ns ago · <error>` after a
  failed poll — the console never claims data it does not have.
- **Poll** every 2 s (`POLL_MS`), in-flight-guarded, backing off to ≤ 15 s while
  failing (`POLL_MAX_MS`, `2^min(failures,3)`), **paused while the tab is hidden** and
  resumed on `visibilitychange` (`poll`/`schedulePoll`).
- **Keyed poll reconcile** (`renderFleet`/`wallEls`/`shipCardHash`, `isLiveCard`): each ship card is patched in place only when
  its content hash changes; the wall's order is rebuilt only when the id sequence
  changed **and no card holds focus** — a card the operator is on, a chosen radio or
  typed text is never destroyed by a poll.
- **Attention-first ordering:** `assets/ranking.mjs` derives severity (§9.4.3: 0
  offline/unpaired/XO off/hung → 1 operator items/open questions/worker error → 2
  stalled/summary stale/usage ≥ 90 %/intent violated → 3 info) and sorts
  attention-first, then summary age, then name; the wall renders labelled groups
  **NEEDS YOU** (open questions) / **RUNNING** / **DARK** (`GROUPS`), each
  with a count. It consumes the server's `summary_age_ms` / `identified` when present.
- **Health → card state** (`healthClass`): `online` → fresh, `degraded` → STALE,
  `unpaired` → UNPAIRED, `link-lost` (anything else) → DARK — from the `health` enum
  string in the contract above.
- **UNIDENTIFIED ship:** a docked ship whose `identified` is `false` renders as
  `UNIDENTIFIED · <last 6 of instance_id>` (`displayName`), never a bare
  "—" (the viewer derives it from label + crew when the flag is absent).
- **404 handling:** `api()` reads the `{ok:false,status,error}` contract
  (falling back to a bare `{error}`), and a ship fetch that 404s never renders a
  phantom card.
- **Answer feedback** (Fleet Inbox, `submitAnswer`): every submit ends in an explicit
  state — pending → `ANSWERED` / inline error — and a **high-severity question, or any
  answer containing a standalone `GO`, needs a CONFIRM second press** that repeats the
  ship + question + answer (`assets/questions.mjs::needsConfirm/confirmText`). Typing
  into an XO pane needs the second-arm confirm when enabled in SETTINGS.
- `shipCardHtml` is the card template's name (#331) — `served_a11y` (8a) anchors on it.

**The login page (#333 + #327).** `login.html` is the designed LCARS welcome (sweep ·
rail · ribbon, `data-theme="lcars"` default, fluid wordmark, ≥ 44 px password field +
show/hide toggle, `100dvh`). It reads `?reason=expired` (shows "Session expired — sign
in to continue") and restores `?next=` only when it is a same-origin path
(`/^\/(?![\/\\])/`, `:244-246`) — the client half of the server-vetted routing in the
contracts section above.

**Accessibility gate (#328).** `viewer/test/served_a11y.test.mjs` is the P3 RED→GREEN
gate: 6 GREEN regression guards (labelled `<nav>`, `role=dialog aria-modal`,
`:focus-visible` ring, reduced-motion CSS, 44 px targets ≤ 900, a text status pill on
every card) and 8 `[RED-until-P3]` cases that **run** but report as `todo` so `main`
stays green; `A11Y_STRICT=1` makes them real failures. On `source-revision-0397`/`source-revision-0398` (no
viewer change between them): strict = 8 pass / 6 fail — (3b) focus trap and (3c) focus
enter/restore now pass; still open are the `<h1>`/`<h2>` landmarks, labelled
`<main>`/`<aside>`, the open-count live region, the on-accent focus outline,
`--text-ghost` contrast (measured 3.1–4.1 : 1 across the four themes) and
`aria-pressed` on the selected card.

**The multi-width UX gate (#332).** `bin/flagbridge-gate.sh` → `bin/flagbridge-gate.mjs`
drives the **live** console over raw Chrome DevTools Protocol (Node ≥ 22's built-in
WebSocket + a local Chrome; nothing downloaded): 1680 / 1180 / 900 / 625 / 390 px ×
`lcars` / `crt` × empty / populated (a deterministic synthetic fleet via a fetch
override), asserting the spec §8 checks (`no_hscroll`, `rail_vertical` /
`rail_horizontal_sticky`, `rail_pills_44`, `min_font_12`, `hero_visible`,
`block_order_1180`, `inbox_in_first_viewport`, `cards_fit_column`, …). It writes
`reports/orchestrator/flagbridge-gate-<date>/verdict.json` (schema `flagbridge-gate/1`:
`target`, `chrome`, `exit_code`, `summary{total,pass,expected_red_failing,hard_failures}`,
per-cell `results[].checks[]`) plus one PNG per cell, and exits non-zero on any failed
check not in its `EXPECTED_RED` set (empty since #330). **Verdict against the `source-revision-0397`
viewer (2026-09-06, Chrome 150): 206/210 pass, 4 hard failures — `min_font_12` at 625
and 390 px in the empty state on both themes (`button.copy` at 11 px).**

**Design source of truth (#329).** `PLANS/nostromo-flag-bridge/design/README.md` maps
spec section ↔ mockup element ↔ live selector ↔ phase (P0 ✅ #325 · P1 ✅ #330 ·
P1-server ✅ #327 · P4-assets ✅ #326 · P2/P3/P4 backlog), next to
`flag-bridge-console-ux-spec-2026-09-06.md` and the two mockups
(`flag-bridge-console{,-lcars}-mockup.html`, which load Google Fonts by design — the
served console does not).

## Docking Code pairing (`nostromo-wire`)

Pairing uses the **`nostromo-wire`** codec crate (`nostromo-wire/`, dependency-free,
shared byte-for-byte by the broker mint side and the console decode side). A code
(`nk1…`, Bech32) encodes the ship's WireGuard `addr`/`port`, a 96-bit `pin` (first
12 bytes of SHA-256 over the ship console-TLS SPKI, widened to 256 after first
contact), and a 16-byte durable `cred` (MASTER_PLAN §13 rows 12/19). It is minted on
the **ship** (the XO window's DOCKING panel, or `bin/nostromo-dock.sh mint`, requiring
the term-only mint token `~/.observer-term/mint.token` — never the pane-env bearer;
the CLI refuses to run inside Claude Code or a non-TTY so a code never lands in a
transcript) and pasted into the console's DOCK form. The browser flow is
`code → VERIFY → DOCK` (`assets/dock.mjs::DockFlow`, states `idle → preview → pairing
→ paired | error`): VERIFY decodes locally with `assets/nk1.mjs` and shows endpoint,
scope hint and the **fingerprint phrase** (the same 64-word list as the broker's
`identity.rs`, so the eyeball match holds) without sending anything; DOCK posts
`/api/dock`. The ship stores only `sha256(cred)`; **first-use binding** records the
first console to consume it and refuses a different one with `403
cred-bound-elsewhere`. Broker side: `broker/src/pairing.rs` + the `/pairing/*` routes;
the console never logs the code or cred. Undocking is `DELETE /api/ships/:id` (#327,
contracts section above) — it drops only the console's in-memory registration; the
ship-side credential is revoked on the ship (`bin/nostromo-dock.sh revoke`).

## Fleet Inbox

Operator questions are broker-owned (`~/.observer-term/questions.json`, `0600`,
atomic; `broker/src/questions.rs`, schema `nostromo.question/1`, ids `<CALLSIGN>-q<n>`).
The XO raises them with `ask_operator`; answers arrive via Slack (mechanically
classified — a `bot_id` author is never the operator) or the console
(`POST /api/questions/:id/answer`, human origin). The console surfaces them as the
FLEET INBOX (`GET /api/questions` → `{open_badge, questions}`; the open count drives
the sweep's ⚑ chip and the NEEDS YOU group); the Flag XO reads them read-only.

## The Flag XO tier (login `flagxo`)

A **headless stream-json Claude** session
(`claude -p --input-format stream-json --output-format stream-json --verbose
--dangerously-skip-permissions`, built by the `nostromo-headless` crate —
`nostromo-headless/src/lib.rs:13` documents it, `:282-284` assemble the argv — which
the broker's `broker/src/headless.rs` also uses). It runs as a **separate
`flagxo`-owned process** — the `nostromo-flagxo` binary
(`flagbridge/src/bin/nostromo-flagxo.rs`, unit `flagbridge/systemd/nostromo-flagxo.service`,
`User=flagxo`, `EnvironmentFile=/home/reviewer/.nostromo-flagxo.env`), which drives the
session via `flagbridge/src/flagxo/driver.rs`. Running under login **`flagxo`** —
separate from the console's `flag` — means the `claude` it spawns is flagxo-owned **by
construction** (no cross-login sudo), so it cannot read the console's credentials
(MASTER_PLAN §5 line 452; decision-6 rejects running the AI under the console login).
The two coordinate only over the console's loopback `/mcp`. **The in-process spawn
no longer exists:** setting `FLAGBRIDGE_FLAGXO` on the console makes the daemon refuse
to start (`server.rs::reject_in_process_flagxo`, `:1475`, #316). Its runtime home is
`~/nostromo-flag/` (`flagbridge/flagxo-home/`, installed by
`flagbridge/bin/install-flagxo-home.sh`):

- `CLAUDE.md`, `FLEET_PLAN.md`, and `.claude/commands/{fleet-tick,fleet-review,flag-standup,flag-standdown}.md`.
- `.mcp.json` points the `flag-bridge` MCP server at
  `${FLAG_BRIDGE_MCP_URL:-http://127.0.0.1:8930/mcp}` with `Authorization: Bearer
  ${FLAGBRIDGE_MCP_TOKEN}` (both from flagxo's env file; the TLS trust anchor is
  `NODE_EXTRA_CA_CERTS` = the console's `console-ca.crt`).
- `.claude/settings.json` **denies** `Bash`, `WebFetch`, `WebSearch` and **allows**
  `Read`, `Glob`, `Grep`, `Write`/`Edit` only under `//home/flagxo/nostromo-flag/**`,
  and `mcp__flag-bridge`.

The **`flag-bridge` MCP tools** (`flagbridge/src/flagxo/mcp.rs`, an rmcp
streamable-HTTP transport mirroring `broker/src/mcp.rs`) are read-only except
`write_fleet_status`: `list_harnesses`, `harness_identity`, `harness_summary`,
`harness_roster`, `fleet_digest`, `read_channel`, `read_bus`, `post_flag`,
`post_bus`, `fleet_plan`, `write_fleet_status`. Every **action** `verb()` returns
`refused: fleet-gate-not-passed` — the G-8 tripwire, proven over the real wire in
`flagbridge/tests/g8_flag_bridge.rs` + `mcp_transport.rs` (+ `flagxo_tls_mcp.rs` over
TLS).

> **Confinement.** `.claude/settings.json`'s deny list binds only when `claude` is
> launched **without** `--dangerously-skip-permissions`; the headless spawn forces
> bypass, so the deny list is defense-in-depth. The driver therefore also passes
> **`--disallowedTools Bash,WebFetch,WebSearch`**, which binds under bypass — proven at
> runtime on reviewnode (`BASH_WAS_DENIED`, recorded in
> `PLANS/nostromo-flag-bridge/research/flagxo-confinement.md`; in-crate check
> `flagbridge/tests/flagxo_confinement.rs`) — and the **OS confinement is the real
> boundary** (`flagbridge/bin/install-flagxo-home.sh:92-98`, MASTER_PLAN §5 line 452):
> a dedicated login, read-only home except `reports/`, egress only to the console
> loopback MCP + Anthropic, no ambient credentials. `DEPLOY.md` §8 is the runbook.

## The `flagbridge/` crate

```
flagbridge/
  Cargo.toml                     lib `flagbridge` + [[bin]] nostromo-flagbridge + [[bin]] nostromo-flagxo
  startup.sh                     dev build+run (flock cargo build, TLS, :8930)
  src/
    main.rs                      console entry (serves the viewer + /api + /mcp on 8930, TLS)
    bin/nostromo-flagxo.rs       the separate-login Flag XO driver process
    lib.rs  server.rs            router, session auth, API contracts (ship_card, json_err,
                                 jsonify_api_errors, sanitize_next), TLS serve, /mcp guard, in-process gate
    fleet.rs model.rs            fleet manager + model (Health / XoState enums → API strings)
    adapter.rs bridge_adapter.rs per-ship HarnessAdapter (dials the ship bridge)
    inbox.rs digest.rs           Fleet Inbox + operator digest
    activity.rs screen.rs        drill-in activity/traffic tail + per-pane live terminal buffer
    audit.rs pin.rs wire.rs tls.rs  hash-chained audit (incl. `undock`), Docking-Code pin, codec glue, TLS (CA + leaf)
    flagxo/{mod,driver,mcp}.rs   Flag XO: shared tools, headless driver, rmcp /mcp transport
  viewer/                        browser UI (embedded): index.html, login.html, README.md
    assets/                      app.js + ES modules: ranking, wall, dock, nk1, questions, mission,
                                 activity, picker, settings, colours, phone · fonts.css + fonts/ · xterm
    test/                        node --test: served_{console,login,dock,a11y} + one per module (145 tests)
  flagxo-home/                   Flag XO runtime home templates (installed to ~/nostromo-flag)
    CLAUDE.md FLEET_PLAN.md .mcp.json README.md .claude/settings.json
    .claude/commands/{fleet-tick,fleet-review,flag-standup,flag-standdown}.md
  systemd/nostromo-flagbridge.service   console unit (User=flag, :8930, MemoryMax=256M)
  systemd/nostromo-flagxo.service       Flag XO unit (User=flagxo, MemoryHigh=1500M/MemoryMax=2G)
  systemd/nostromo-flagxo.env.example   template for /home/reviewer/.nostromo-flagxo.env
  bin/install-flagxo-home.sh     lay flagxo-home into /home/reviewer/nostromo-flag
  tests/                         daemon, fake_ship, g8_flag_bridge, mcp_transport, tls_pin,
                                 server_tls_serve, flagxo_tls_mcp, flagxo_confinement, p1_server,
                                 flag_{lease,driver_lease,posts,reads}, digest_slack,
                                 fleet_{activity,control,detail,screen}
```

Repo-level companions: `bin/flagbridge-gate.{sh,mjs}` (the UX gate),
`bin/nostromo-dock.sh` (ship-side Docking Code CLI), `DEPLOY.md` (reviewnode runbook),
`PLANS/nostromo-flag-bridge/design/` (spec + mockups).

## Where it sits in the wider NOSTROMO v3 stack

Each **ship** is an unchanged NOSTROMO v3 harness on its own box/login:

- `broker/` → **`nostromo-broker`** (loopback `127.0.0.1:891N`): the pty broker + MCP;
  owns all federation state (`~/.observer-term/{token,pairing.json,console-identity.key}`
  — the identity pair is `console-identity.{key,crt}`, `broker/src/identity.rs:171-186`;
  the bridge serves TLS from those exact files);
  H7 console-lease + `origin` guards (`broker/src/registry.rs`, `SECURITY.md`).
- `term/` → **`nostromo-term`** × N: the pty windows; the XO pane is `role=controller`,
  Crew panes are `role=worker`.
- `bridge/` → **`nostromo-bridge`** (WG IP `:892N`, TLS): the stateless network shell
  the console dials.
- `backend/` → **`nostromo-observer`**: the v1 hook-telemetry daemon (independent).

Shared seam crates: **`nostromo-wire`** (Docking-Code codec), **`console-auth`**
(the enforcement middle layer), **`nostromo-headless`** (the headless driver, shared
by the broker and the Flag XO), **`nostromo-slack`** (Slack helpers). The Flag Bridge
adds `flagbridge/` and the `flagxo` tier on top; nothing in the ship stack changes.

See `SECURITY.md` for the threat model and `DEPLOY.md` for the reviewnode runbook.
