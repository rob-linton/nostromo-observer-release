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

## Topology (reviewnode + WireGuard)

Grounded in MASTER_PLAN §9.4.1 ("One picture"):

```
 laptop / phone (Captain)                         WireGuard 192.0.2.47/24
 ┌────────────────────────┐  HTTPS + cookie   ┌───────────────────────────────────────────┐
 │ browser: FLAG BRIDGE   │◀────────────────▶│ nostromo-flagbridge :8930  (login `flag`)   │
 │ fleet cards · xterm.js │                  │ fleet model · N HarnessAdapters · inbox     │
 └────────────────────────┘                  │ audit · own TLS · MCP for the Flag XO       │
                                             └──┬─────────┬─────────┬───────────┬─────────┘
                       pinned TLS + nkc1_ bearer │         │         │           │ loopback MCP (verbs + read-only)
                       (one per ship, dial-in)   ▼         ▼         ▼           ▼
   Ship DALLAS  operator2@reviewnode            Ship RIPLEY   Ship on mirror   ┌───────────────────────┐
 ┌────────────────────────────────────┐                   server …        │ Flag XO (login flagxo) │
 │ nostromo-bridge 192.0.2.101:892N TLS │  ← peer auth, scopes,             │ headless stream-json   │
 │   stateless auth/fan-out shell     │     /api/identity /api/summary    │ claude, ~/nostromo-flag│
 │ nostromo-broker 127.0.0.1:891N     │  ← loopback: /identity /summary   │ FLEET_PLAN·FLEET_STATUS│
 │   ~/.observer-term/{token,         │     /pairing/* /bridge/announce   └──────────┬────────────┘
 │     pairing.json, console-id.key}  │                                              │ 🚩 verbs via Slack
 │ nostromo-term × N · XO pane        │  ← DOCKING panel mints the code              ▼  -plan / -ask
 └────────────────────────────────────┘                                    each ship's /tick polls
```

Everything runs on **reviewnode** (MASTER_PLAN §5 line 6): the console and the Flag XO
are separate logins, memory-capped and PSI-gated; the laptop was rejected.

> **Console login — `flagbridge` (deployed) vs `flag` (plan).** MASTER_PLAN §5/§9.4.1
> name the console login `flag`. The shipped systemd unit runs it as
> **`User=flagbridge`** (`flagbridge/systemd/nostromo-flagbridge.service:11`,
> `WorkingDirectory=/home/reviewer`). The concrete commands in `DEPLOY.md` use
> `flagbridge` because that is what the unit requires; `flag` is the plan's name for
> the same role.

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
`FLAGBRIDGE_BIND` (default `127.0.0.1:8930`, `flagbridge/src/server.rs`). It serves
two audiences on the same port:

- **The human viewer** (browser, cookie-session-gated). Router
  (`flagbridge/src/server.rs::app`): public `/healthz`, `GET|POST /login`, `/logout`,
  `/assets/*`; session-gated `/`, `GET /api/fleet`, `GET|DELETE /api/ships/:id`,
  `GET /api/ships/:id/ws`, `GET /api/ships/:id/scrollback`, `POST /api/ships/:id/input`,
  `POST /api/ships/:id/control`, `GET /api/questions`, `POST /api/questions/:id/answer`,
  `POST /api/dock`. The session password is `FLAGBRIDGE_PASS` (a one-time password is
  logged at startup if unset — `flagbridge/startup.sh:23-25`). The per-ship routes,
  their error contract, the ship shape and the login routing are specified in
  "Console API contracts" below.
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
- **Console browser-facing identity** (`load_or_generate_identity`): a P-256
  self-signed cert served on 8930, mirroring the broker's H2 identity; the pin is
  `sha256(public_key_der())[:12]`. `FLAGBRIDGE_TLS=0` is a plaintext-loopback escape
  hatch (`flagbridge/startup.sh:26`).
- **Ship-side pinned-cert client** (`pinned_client_config`): the console dials each
  ship's bridge over `wss`/`https` with a verifier that checks
  `sha256(served-SPKI)[:pin.len()] == pin` — the Docking Code pin (SSH-style TOFU: the
  pin IS the trust anchor; a mismatch fails the handshake **before** any HTTP request,
  so the credential never leaves). Paired with the `nkc1_` bearer per ship.

**Console layout in the fleet model.** `FleetManager` holds N `HarnessAdapter`s
(`flagbridge/src/{fleet,adapter,bridge_adapter}.rs`), the Fleet Inbox
(`flagbridge/src/inbox.rs`), the digest (`flagbridge/src/digest.rs`), the model
(`flagbridge/src/model.rs`), the hash-chained audit (`flagbridge/src/audit.rs`), the
Docking-Code pin logic (`flagbridge/src/pin.rs`), and the wire glue
(`flagbridge/src/wire.rs`). The console never stores a ship's broker bearer,
`BRIDGE_PASS`, ship TLS key, or Slack token — only its own credentials + `nkc1_` per
ship (`SECURITY.md`).

## Docking Code pairing (`nostromo-wire`)

Pairing uses the **`nostromo-wire`** codec crate (`nostromo-wire/`, dependency-free,
shared byte-for-byte by the broker mint side and the console decode side). A code
(`nk1…`, Bech32) encodes the ship's WireGuard `addr`/`port`, a 96-bit `pin` (first
12 bytes of SHA-256 over the ship console-TLS SPKI, widened to 256 after first
contact), and a 16-byte durable `cred` (MASTER_PLAN §13 rows 12/19). It is minted on
the **ship** (DOCKING panel or `bin/nostromo-dock.sh`, requiring the term-only mint
token — never the pane-env bearer) and pasted into the console's `/api/dock`. The
ship stores only `sha256(cred)`; **first-use binding** records the first console to
consume it and refuses a different one with `403 cred-bound-elsewhere`. Broker side:
`broker/src/pairing.rs` + the `/pairing/*` routes; the console never logs the code or
cred.

## Fleet Inbox

Operator questions are broker-owned (`~/.observer-term/questions.json`, `0600`,
atomic; `broker/src/questions.rs`, schema `nostromo.question/1`, ids `<CALLSIGN>-q<n>`).
The XO raises them with `ask_operator`; answers arrive via Slack (mechanically
classified — a `bot_id` author is never the operator) or the console
(`POST /api/questions/:id/answer`, human origin). The console surfaces them as fleet
cards; the Flag XO reads them read-only.

## The Flag XO tier (login `flagxo`)

A **headless stream-json Claude** session
(`claude -p --input-format stream-json --output-format stream-json --verbose
--dangerously-skip-permissions`, the command proven in `broker/src/headless.rs:5-7`
and extracted into the `nostromo-headless` crate). In deployment it runs as a
**separate `flagxo`-owned process** — the `nostromo-flagxo` binary
(`flagbridge/src/bin/nostromo-flagxo.rs`, unit `flagbridge/systemd/nostromo-flagxo.service`,
`User=flagxo`), which drives the session via `flagbridge/src/flagxo/driver.rs`. Running
under login **`flagxo`** — separate from the console's login — means the `claude` it
spawns is flagxo-owned **by construction** (no cross-login sudo), so it cannot read the
console's credentials (MASTER_PLAN §5 line 452; decision-6 rejects running the AI under
the console login). The two coordinate only over the console's loopback `/mcp`. (A
`FLAGBRIDGE_FLAGXO=1` in-process spawn exists in the console for dev, but it runs the AI
as the console login and is NOT used for deploy — see `DEPLOY.md §8`.) Its runtime home
is `~/nostromo-flag/` (`flagbridge/flagxo-home/`, installed by
`flagbridge/bin/install-flagxo-home.sh`):

- `CLAUDE.md`, `FLEET_PLAN.md`, and `.claude/commands/{fleet-tick,fleet-review,flag-standup,flag-standdown}.md`.
- `.mcp.json` points the `flag-bridge` MCP server at
  `${FLAG_BRIDGE_MCP_URL:-http://127.0.0.1:8930/mcp}` with `Authorization: Bearer
  ${FLAGBRIDGE_MCP_TOKEN}`.
- `settings.json` **denies** `Bash`, `WebFetch`, `WebSearch` and **allows** `Read`,
  `Glob`, `Grep`, `Write`/`Edit` only under `/home/reviewer/nostromo-flag/**`, and
  `mcp__flag-bridge`.

The **`flag-bridge` MCP tools** (`flagbridge/src/flagxo/mcp.rs`, an rmcp
streamable-HTTP transport mirroring `broker/src/mcp.rs`) are read-only except
`write_fleet_status`: `list_harnesses`, `harness_identity`, `harness_summary`,
`harness_roster`, `fleet_digest`, `read_channel`, `read_bus`, `post_flag`,
`post_bus`, `fleet_plan`, `write_fleet_status`. Every **action** `verb()` returns
`refused: fleet-gate-not-passed` — the G-8 tripwire, proven over the real wire in
`flagbridge/tests/g8_flag_bridge.rs` + `mcp_transport.rs`.

> **Confinement.** `settings.json`'s deny list binds only when `claude` is launched
> **without** `--dangerously-skip-permissions`; the headless spawn currently forces
> bypass, so the deny list is defense-in-depth and the **OS confinement is the real
> boundary** (`flagbridge/bin/install-flagxo-home.sh:92-98`, MASTER_PLAN §5 line 452):
> a dedicated login, read-only home except `reports/`, egress only to the console
> loopback MCP + Anthropic, no ambient credentials. The Phase-0 test (§S8.5) is the
> hard gate — see `DEPLOY.md` and the evidence artifact
> `PLANS/nostromo-flag-bridge/research/flagxo-confinement.md`.

## The `flagbridge/` crate

```
flagbridge/
  Cargo.toml                     lib `flagbridge` + [[bin]] nostromo-flagbridge
  startup.sh                     dev build+run (flock cargo build, TLS, :8930)
  src/
    main.rs                      binary entry (serves viewer + /mcp on 8930)
    lib.rs  server.rs            router, TLS serve, /mcp bearer guard
    fleet.rs model.rs            fleet manager + model
    adapter.rs bridge_adapter.rs per-ship HarnessAdapter (dials the ship bridge)
    inbox.rs digest.rs           Fleet Inbox + operator digest
    audit.rs pin.rs wire.rs tls.rs  hash-chained audit, Docking-Code pin, codec glue, TLS
    flagxo/{mod,driver,mcp}.rs   Flag XO: shared tools, headless driver, rmcp /mcp transport
  viewer/                        browser UI: index.html, login.html, assets/, test/
  flagxo-home/                   Flag XO runtime home templates (installed to ~/nostromo-flag)
    CLAUDE.md FLEET_PLAN.md .mcp.json settings.json README.md
    .claude/commands/{fleet-tick,fleet-review,flag-standup,flag-standdown}.md
  systemd/nostromo-flagbridge.service   console unit (User=flagbridge, :8930, MemoryMax=256M)
  bin/install-flagxo-home.sh     lay flagxo-home into /home/reviewer/nostromo-flag
  tests/                         daemon, fake_ship, g8_flag_bridge, mcp_transport, tls_pin,
                                 flag_{lease,driver_lease,posts,reads}, digest_slack
```

## Where it sits in the wider NOSTROMO v3 stack

Each **ship** is an unchanged NOSTROMO v3 harness on its own box/login:

- `broker/` → **`nostromo-broker`** (loopback `127.0.0.1:891N`): the pty broker + MCP;
  owns all federation state (`~/.observer-term/{token,pairing.json,console-id.key}`);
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
