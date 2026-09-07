# Flag bridge XO grid — does the data path exist?

**Question asked (operator directive 2026-09-07 09:32):** show every ship's XO in a grid on one
screen, in real time, Flag XO top-left, with expand-to-drill-in and a way back.

**Short answer: the data path exists end to end and is already running.** A console client can
subscribe to one remote ship's XO pane and receive its live terminal bytes today. Nothing needs
to be built in the broker or the bridge. Two small console-side gaps and one latent defect are
named below; only the Flag XO tile has no data source at all.

Every claim here was read from source at the cited line, and the central one was additionally
probed against the live console. Where I could not establish something, it says so.

---

## 1. What the console gets from a docked ship today

A **live per-pane byte stream**, not a summary poll. The full path:

| hop | where | what |
|---|---|---|
| ship pty → broker | `broker/src/routes.rs:71` `/panes/:id/output` | per-pane byte stream |
| broker → bridge | `bridge/src/fanout.rs:542` `pane_upstream` / `:568` `stream_colour` | one upstream WS **per pane**; first frame is a ring snapshot, then deltas |
| bridge ring | `bridge/src/fanout.rs:99` `PaneHub`, cap `bridge/src/main.rs:60` `PANE_RING_CAP = 256 KB` | per-pane byte ring + monotonic `seq` |
| bridge → console | `bridge/src/fanout.rs:349` `/ws`, frames `snap` / `out` | `sub`/`unsub` filtering, `bridge/src/fanout.rs:757` |
| console ← ship | `flagbridge/src/bridge_adapter.rs:547` `subscribe` | one WS per ship + heartbeat ping/pong |
| console decode | `flagbridge/src/bridge_adapter.rs:377` / `:386` | `Envelope::Snap` / `Out` → `HarnessEvent`, seq-deduped |
| console store | `flagbridge/src/server.rs:2293` (`Ev::Out`), `:2312` (`Ev::Snap`) → `flagbridge/src/screen.rs:52` `push` | per-pane tail, cap `screen.rs:15` `TAIL_CAP = 256 KB` |
| console → its viewer | `flagbridge/src/server.rs:2441` `/api/ships/:id/ws`, handler `:2924` | **per-pane**: `?pane=<id>`, snapshot then deltas |

The last hop is the one that matters for the grid, and it already does exactly what is needed —
`ship_terminal_ws` (`flagbridge/src/server.rs:2937`) sends the pane's current tail as a `snap`
first (`:2944`) then streams that pane's chunks (`:2953`).

**The console subscribes to EVERY pane on EVERY ship, right now.** `run_ship` calls
`adapter.subscribe(&[])` (`flagbridge/src/server.rs:2238`) with an empty pane list, and
`subscribe` only sends a `sub` frame `if !sub_ids.is_empty()` (`bridge_adapter.rs:597`). The
bridge's filter starts as `None` (`bridge/src/fanout.rs:686`) and `None` means *every* pane —
asserted by the bridge's own test, `passes_sub_filter(&snap_a, &None)` (`fanout.rs:973`).

Probed live rather than only read: on the docked ship the console holds **15,063 bytes** of
scrollback for the controller pane and **117 bytes** for a worker pane, via
`GET /api/ships/:id/scrollback?pane=…`. It is buffering non-XO panes.

**The XO is identifiable.** `PaneSummary.role` (`bridge/src/fanout.rs:43`) and
`controller_pane()` = `roster.iter().find(|p| p.role == "controller")`
(`flagbridge/src/fleet.rs:46`).

---

## 2. Does it scale to N ships at once?

**The expensive part is already being paid, and it does not grow when the grid is added.**
Per docked ship the console spawns exactly two tasks — `run_ship` (the WS) and
`poll_ship_health` (HTTP, default 30 s, `flagbridge/src/server.rs:716`) — at
`server.rs:1002` and `:1009`. So N ships = N WS + N pollers, regardless of what the viewer
displays.

Real constants:

- `PANE_RING_CAP = 256 KB` per pane on the bridge (`bridge/src/main.rs:60`)
- `TAIL_CAP = 256 KB` per pane on the console (`flagbridge/src/screen.rs:15`)
- `FANOUT_CAP = 2048` chunks, console broadcast, **per ship** (`flagbridge/src/screen.rs:17,43`)
- `FAN_CHANNEL_CAP = 2048`, bridge broadcast (`bridge/src/main.rs:62,217`)

Memory at 6 ships × 5 panes: 30 × 256 KB ≈ **7.5 MB** of tails on the console. Negligible.

**There is no throttle anywhere on the byte path.** `stream_colour`
(`bridge/src/fanout.rs:568-585`) fans every upstream frame immediately — one pty chunk becomes
one base64 JSON envelope. Frame rate = pty output rate, inflated 4/3 by base64.

The real per-frame cost is on the console, in `Ev::Out` (`server.rs:2293-2308`): for **every
chunk of every pane of every ship** it takes the ship mutex, linear-scans the roster to resolve
a label, appends to an activity ring, then appends to the pane tail. That is the binding
constraint, and it is CPU, not memory or connections.

**Adding the grid does not change any of the above.** It adds only console→browser sockets.

---

## 3. Tile vs drill-in — they should be different subscriptions

Yes, and the split is cheap because the upstream cost is fixed.

**What already exists for a tile, with no bytes at all.** `PaneSummary`
(`bridge/src/fanout.rs:40-84`) carries `label`, `role`, `ready`, `paused`, `user_active`,
`connected`, `idle_for_secs`, `cols`, `rows`, `headless_state`, and — from H6 — `topic`,
`model`, `cwd`, `started_at_ms`, `console_active_by`. `/api/fleet`
(`flagbridge/src/server.rs:1590` `fleet_snapshot` → `ship_card`) already returns a derived
`xo` **state** (Off / Operator / Parked / Hung / Busy / PlanDone / Stalled / Idle,
`flagbridge/src/fleet.rs:55`), and the viewer already polls it every 2 s
(`flagbridge/viewer/assets/app.js:21` `POLL_MS = 2000`).

**There is already a rendered TEXT GRID one hop away — and it is the right tile backing.**
The broker serves `/panes/:id/screen` (`broker/src/routes.rs:62`), returning
`{pane_id, cols, rows, text}` (`routes.rs:1021-1026`) — the pane's viewport as plain text, no pty bytes
and no terminal emulator needed. The bridge already knows how to call it:
`bridge/src/broker.rs:173-174` `get_screen` builds `"{broker_http}/panes/{id}/screen"`, used
today by the `mono_fallback` path (`bridge/src/fanout.rs:600`). Worth knowing for the Flag XO
question: for a **headless** pane this same endpoint returns a rendered *transcript* rather
than a pty screen (`routes.rs:1016-1017`, `crate::headless::transcript_from_pane`) — so the
text-grid shape already has a headless variant, if the Flag XO is ever given a pane at all.

**But the bridge does not expose it over REST**, so the console cannot reach it: the bridge's
pane routes are `scrollback` / `input` / `control` only (`bridge/src/main.rs:343-345`), and
there is no `api_screen` handler anywhere in that file. Adding one is ~3 lines, an exact mirror
of the existing proxy:

```rust
// bridge/src/main.rs, mirroring api_scrollback at :712
async fn api_screen(State(state): State<AppState>, Path(id): Path<String>) -> Response {
    broker::proxy_get(&state, &format!("/panes/{id}/screen")).await
}
```

**Recommended split:**

- **Tile** — `/api/fleet` at the existing 2 s cadence for the badge (state, topic, model,
  idle), plus a low-rate **text-grid** snapshot per XO pane via the passthrough above. That
  gives a legible, genuinely-updating tile for the cost of a small JSON poll. Do **not** open
  a live byte socket per tile just to render a thumbnail.
- **Drill-in** — the existing `/api/ships/:id/ws?pane=<xo_pane_id>`, full rate, one at a time.
  Typing already works: `/api/ships/:id/input` takes a `pane_id`
  (`flagbridge/src/server.rs:2854-2864`).

If the operator wants tiles genuinely *live* rather than badge-only, N live sockets is
affordable — the ship bridge viewer already runs N live xterms in a tile grid
(`bridge/viewer/assets/app.js:46` `gridCols`, `:79` `scrollback: 5000`) — but read the defect
below first, because it bites tiles harder than it bites a single drill-in.

---

## 4. The Flag XO tile

**Not on station as a streamable pane, and it cannot be made one without new work.** The Flag
XO is a **headless** session, not a pty: `flagbridge/src/flagxo/driver.rs:13` uses
`nostromo_headless::{HeadlessEvent, HeadlessSession}`, driven turn-by-turn on a timer —
`/fleet-tick` every 30 min, `/fleet-review` every 4 h, no `/loop`
(`driver.rs:17-19`). There is **no pty anywhere in `flagbridge/src`**.

It reaches the console as an **MCP client**, not as a pane: `/mcp` is mounted at
`flagbridge/src/server.rs:2521`, and `HarnessView` (`server.rs:1988`) is what the Flag XO can
*see*, not what a viewer can render.

`HeadlessEvent` appears **only** in `driver.rs`, and only for overflow detection
(`driver.rs:79-80`). Nothing retains it, nothing broadcasts it, and no route exposes it — the
console's full route table is `server.rs:2438-2456`.

So a top-left Flag XO tile has **no data source today**, not even a transcript. Note also that
it would be categorically different from the others even once built: a 30-minute turn cadence
is not "real time" in the sense the other tiles are.

---

## A latent defect the grid will expose

`ship_terminal_ws` swallows broadcast lag:

```rust
// flagbridge/src/server.rs:2961
Err(RecvError::Lagged(_)) => {} // a slow viewer skipped some — keep going
```

The bridge, on the same condition, repaints (`bridge/src/fanout.rs:697-701`, `send_initial`).
For a terminal, silently skipped bytes mean lost escape sequences and a permanently diverged
screen — there is no resync until the ship happens to send a fresh `snap`.

This bites a **grid** harder than a single drill-in, for three compounding reasons: each tile is
an independent receiver; browsers throttle background tabs, which is exactly what causes lag;
and each socket receives **every pane's** chunks for its ship and discards the non-matching ones
(`server.rs:2953,2960`), so each tile's receive rate is the whole-ship rate, not its pane's.

---

## Recommendation — smallest data path that satisfies the directive

1. **Build nothing in the broker or the bridge.** The path exists and is already open.
2. ~~**Expose the XO pane id on the fleet card.**~~ **DONE — and widened.** Shipped as
   `crew_tiles {xo_pane_id, panes}` on `ship_card`, so the fleet card carries the XO id *and*
   the full pane list. Widened because the operator's directive moved from an XO grid to
   tiling **all** of a ship's terms, which needs the roster, not just one id. See §6.
3. **Fix the `Lagged` resync** before N tiles ship — mirror the bridge and re-send the tail as a
   `snap`. Cheap, and it prevents a class of "the tile is lying" bug that is very hard to
   diagnose from a screenshot.
4. **Tiles from `/api/fleet`, drill-in from the existing per-pane WS.** Do not stream N full
   terminals to make thumbnails.
5. **Expose the broker's text grid through the bridge** if tiles should show live content
   rather than a badge — still the right call, but **"~3 lines" was too optimistic**: it is
   three *additions*, not one. The bridge route is one line; the flag-wire adapter also needs a
   `screen()` method (it has none), and the console needs a route. Measured in §6.
6. **Flag XO tile: decide what it shows.** It cannot be a terminal. The honest options are a
   status/last-turn card from the driver's state, or a new transcript feed built from
   `HeadlessEvent` — which does not exist yet and is the only real build in this feature.

## How this was checked

Every `file:line` above was verified mechanically against the cited line after drafting; two
were wrong (derived from a `sed` offset window rather than absolute numbers) and were corrected
before this was committed.

An independent adversarial pass then re-checked each claim against source: **140 agents, 133
confirmed, 3 refuted**. None of the three refuted claims appear in this document — they were
intermediate findings that did not survive, and they are recorded here so the count is not
mistaken for unanimity:

1. "the *only* rate-limited path on the ship side is the mono fallback" — over-broad; other
   rate limiters exist elsewhere in the broker. This document's narrower claim (no throttle on
   the *byte* path) was not challenged.
2. a claim that the activity distiller's dedup is what makes a 2-3 line excerpt legible as a
   tile — the dedup is real but the consequence did not hold.
3. "the broker's rendered text grid is unreachable from the console" — **false, and usefully
   so**: it is reachable one hop away, which is what produced the text-grid recommendation
   above.

## What I could not establish

- I did not measure the actual frames/sec of a busy pane; the claim "no throttle" is from the
  code path, not from a measurement.
- I did not verify how the browser behaves with N simultaneous xterm instances at flag-bridge
  scale; the evidence that it is viable is the ship bridge doing it one level down, not a test
  at N ships.

---

# 6. Nested tiling — to w1, three answers from live measurement (w4, 2026-09-07)

The directive moved on from an XO grid. Operator, verbatim:

> "When you tile all of the ship bridges, make it so i can display the full functionality of
> the ship bridge in the tile. so if i want to show all of the terms tiled in the ship bridge,
> i can, so its like the original ship bridge, but with the ability to tile them for the
> entire fleet"

Gate: `bin/check-tile-full-ship-bridge.sh`. Everything below is measured on reviewnode against the
live docked ship `594ed520…` (6 crew panes) through the real cookie-gated console — not
derived from source reading, which is what §1–§5 above did.

**A method note, because it nearly fooled me.** The console's 401 body is **67 bytes**, which
reads exactly like a plausibly-small payload. My first size run reported "67 B" for every
endpoint and looked like a wonderful result. **Probe `HTTP 200` before trusting any byte count
from `/api/*`.**

## 6.1 `/panes/:id/screen` does NOT reach a docked ship's crew

§5 above said the text grid is "reachable one hop away". Measured: the hop is **not** one, and
today the answer is a flat no.

| layer | file | has `/screen`? |
|---|---|---|
| broker | `broker/src/routes.rs:62`, `:1007` | **yes** — `{pane_id, cols, rows, text}` |
| ship bridge | `bridge/src/main.rs:337-345` | **no** — only `/api/panes`, `…/scrollback`, `…/input`, `…/control` |
| flag-wire adapter | `flagbridge/src/bridge_adapter.rs` | **no** — `scrollback`, `input`, `control`, `paused`, `usage`, `slots` |
| console | `flagbridge/src/server.rs` | **no** |

Probed live: `GET /api/ships/:id/screen?pane=…` → **HTTP 404**.

**`scrollback` DOES reach, for every pane**: `GET /api/ships/:id/scrollback?pane=<id>&lines=N`
returned **HTTP 200 on all six**. Two properties to know before building on it:

**(a) `text` is double-encoded.** The adapter returns the bridge's response *body* verbatim
(`bridge_adapter.rs:772-790`, `resp.text()`) and the console wraps that string:

```jsonc
{ "ok": true, "text": "{\"pane_id\":\"…\",\"text\":\"  ⏵⏵ bypass permissions…\",\"total_lines_available\":0}" }
```

`d.text` is a JSON **document as a string**. Rendering it into a terminal widget shows raw
JSON — **on the pty pane, the one tile that would otherwise have worked.** The screen text is
`JSON.parse(d.text).text`.

**(b) `lines` is silently dropped.** `bridge/src/main.rs:712` proxies without forwarding the
query, so `&lines=500` never reaches the broker. Not a blocker; just don't debug it.

## 6.2 Cost — both earlier estimates were right, about different endpoints

That is why they disagreed. Measured, gzip off, one live ship:

| request | bytes |
|---|---|
| `/api/fleet` (the wall) | **1,246 B** |
| `/api/ships/:id` (drill-in) | **120,886 B** — and 302,664 / 353,750 B on other samples |
| `…/scrollback`, **headless** pane | **117 B** (×5) |
| `…/scrollback`, **pty** pane | **10,855 B** |
| all six panes | **11,340 B** |

**"117 B – 13 KB" was scrollback and is correct.** **"~2.1 MB for six tiles" was
`/api/ships/:id` and is also correct** (6 × ~354 KB). The detail document swings 120–354 KB
because it carries two bounded rings whose fullness varies. One sample's breakdown:

| field | bytes | share |
|---|---|---|
| `bus` | 88,150 | 73.5% |
| `activity` | 28,673 | 23.9% |
| `summary` | 4,568 | 3.8% |
| **`crew_panes`** | **1,964** | **1.6%** |

**So the wall must not fetch `/api/ships/:id` per ship** — it would move 0.7–2.1 MB per refresh
to use 1.6% of it. Poll `/api/fleet` for the whole wall (~1.2 KB + ~2 KB/ship) and fetch pane
*content* only for tiles that are actually expanded.

## 6.3 The headless trap is worse than raw JSON — it is silent

Five of six panes are headless. Their scrollback is **117 bytes, HTTP 200**, verbatim:

```json
{"ok":true,"text":"{\"pane_id\":\"01a076b7-…\",\"text\":\"\",\"total_lines_available\":0}"}
```

**`text` is empty.** A headless tile built on scrollback renders **nothing at all** — not raw
JSON — with a 200 and no error, five tiles in six. A blank tile looks like a quiet worker, so
this would ship looking like it worked.

The cause is which ring each route reads: `pane_scrollback` reads `ring_text`, which a headless
pane never populates (its output is NDJSON in `ring_raw`). Only `pane_screen` calls
`transcript_from_pane`, which reads `ring_raw` — and that is the route §6.1 shows is
unreachable. The transcript renderer exists and is correct; it simply cannot be reached.

**What a headless tile should render instead: state, not output.** Every field is already on
each pane in `crew_tiles.panes`, so no extra request:

| field | type | use |
|---|---|---|
| `headless` | bool | **the branch** — `true` → state tile, `false` → terminal tile |
| `headless_state` | string | **the headline.** Closed set `starting` \| `working` \| `idle` \| `error` (`nostromo_headless::headless_state`). `error` = the pane's last turn ended `is_error:true` — a real fault, style it loudly |
| `idle_for_secs` | int | "idle 59m"; with `headless_state` this is the whole status line |
| `label` | string | tile title |
| `role` | string | frozen wire value `controller`/`worker` → display XO/Crew |
| `cwd` | string | which clone it is working in — the best single line of context |
| `ready`, `connected`, `paused`, `user_active` | bool | badges |
| `cols`, `rows` | int | pty geometry; not meaningful for a headless tile |
| `started_at_ms` | int | uptime |

A pty pane carries **no `headless_state`** (`skip_serializing_if = "Option::is_none"`). That
absence is a reliable discriminator, but branch on `headless`, which is always present.

Real transcript text in a headless tile needs `/panes/:id/screen` proxied through bridge →
adapter → console (§6.1). Deliberately **not** built here: it is speculative until the state
tile is shown to be insufficient.

## 6.4 What shipped with this document

The gate's assertion 1 reads `flagbridge/src/fleet.rs` for a crew pane list; the fleet card
carried `crew: 6`, a **count**.

- **`flagbridge/src/fleet.rs`** — `CrewTiles { xo_pane_id, panes }` + `crew_tiles()`.
- **`flagbridge/src/server.rs`** — `ship_card` emits `crew_tiles`, so it is on `/api/fleet` as
  well as the drill-in. Additive; `crew` is unchanged.

```jsonc
// GET /api/fleet → ships[i]
"crew": 6,
"crew_tiles": {
  "xo_pane_id": "01a07680-…",        // null when no controller pane is connected
  "panes": [ { "id": "…", "label": "docs-deploy", "role": "worker", "headless": true,
               "headless_state": "idle", "idle_for_secs": 3566, "ready": true,
               "connected": true, "paused": false, "user_active": false,
               "cwd": "/home/reviewer/src/sampleproject5", "cols": 100, "rows": 32,
               "started_at_ms": 1788698129055 }, … ]
}
```

`xo_pane_id` exists for the per-tile **"XO only vs all crew tiled"** toggle — it is which pane
to keep when a tile collapses. It is `null` rather than a guess when no controller is
connected; defaulting to `panes[0]` would put an arbitrary worker under the XO toggle. The pane
shape is the **same `PaneSummary`** the drill-in serves: two pane shapes in one API is a trap
where the wrong one reads as absent fields rather than false ones.

Cost ~2 KB/ship — a six-ship wall goes from ~2 MB to ~13 KB.

Tests: 4 unit (`fleet.rs`) + 2 integration (`tests/fleet_crew_tiles.rs`, a fake ship with the
live 5-headless/1-pty roster). Each proven RED first; the integration pair against its real
failure mode — the projection existing but wired to the drill-in only.

**Not touched:** `flagbridge/viewer/index.html` and `assets/app.js`. w1 owns those. The gate's
remaining failure (`data-tilemode|tileMode|tile-mode`) is the per-tile toggle, in that surface.

## 6.5 Summary

1. **`/panes/:id/screen` does not reach a docked ship** — three layers missing, not one hop.
   `scrollback` does reach, for every pane.
2. **Poll `/api/fleet`, never `/api/ships/:id` per ship** — 1.2 KB + 2 KB/ship vs 120–354 KB
   per ship. Content only for expanded tiles.
3. **Headless tiles render `headless_state` + `idle_for_secs`, not output** — scrollback comes
   back empty for them, silently.
4. `crew_tiles` is on the fleet card; assertion 1 flips to PASS.
5. If you render a pty tile from scrollback, unwrap it: `JSON.parse(d.text).text`.
