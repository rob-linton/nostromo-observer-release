# For w1: what should back a wall tile?

**The question was "text grid or terminal socket?". The answer is neither, for most tiles —
because most crew panes are not terminals at all.**

On the ship currently docked to the console, **5 of its 6 panes are headless** (`headless: true`,
`headless_state: idle`): no pty, no ANSI, no terminal. Their `/panes/:id/output` carries
stream-json NDJSON, and a tile that feeds those bytes to xterm.js renders raw JSON. Only the
**XO** is a real pty. So:

| pane kind | count on the docked ship | what a tile should show |
|---|---|---|
| XO (controller) | 1 | a real terminal — **keep the WS socket** |
| crew (headless workers) | 5 | an NDJSON **transcript**, not a terminal and not a text grid |

The ship bridge already does exactly this split — `bridge/viewer/assets/app.js:226,234` branch on
`p.sum.headless` and call `writeHeadless(...)` instead of writing to the terminal. **w1 needs the
same branch**; without it, five of six tiles per ship show JSON.

For the one pane where the original question genuinely applies — the XO — the answer is still
**no, do not use the text grid**, for two independent reasons:

1. **The ship path has no text-grid endpoint.** The bridge exposes exactly three pane routes:
   `scrollback`, `input`, `control` (`bridge/src/main.rs:343-345`). No `/api/panes/:id/screen`,
   no `api_screen` handler. The broker has it; a console cannot reach it.
2. **Measured, the socket is cheaper in steady state** — 3.07 KB/s versus 5.3 KB/s for a
   2-second poll.

**The socket is not the expensive thing. The socket COUNT and its opening frame are.** Fix
those — see *The recommendation*.

---

## Correcting numbers I published earlier

I gave the orchestrator two figures that were wrong, and they are corrected here because w1 would
otherwise design against them:

- **"A tile's opening frame is 117 B – 13 KB."** Wrong — I measured
  `/api/ships/:id/scrollback`, which is **proxied to the ship**, not the console's own tail. The
  tile's opening frame is `screens.tail(&pane)` (`flagbridge/src/server.rs:2944`). Opening the
  real socket and reading it: **349,601 wire bytes** — 349,528 base64 chars decoding to exactly
  **262,144 bytes**, i.e. the tail sitting at its full `TAIL_CAP` (`screen.rs:15`). It is full
  because `Ev::Snap` clears and refills it from the bridge's 256 KB ring snapshot.
- **"Steady state 0.6–1.6 KB/s."** That was the *broker* hop, before base64 and before the JSON
  envelope. At the browser hop the XO tile measures **3,066 B/s**.

Everything below was measured directly or read at the cited line.

---

## 1. What `/panes/:id/screen` returns, and how current it is

A **live viewport-plus-scrollback snapshot**, not a stale ring. The term serialises its buffer
and the broker replaces the string wholesale:

```rust
// broker/src/ws.rs:247, on every TermToServer::Screen frame
*pane.screen_text.lock().await = text;
```

Served at `broker/src/routes.rs:62`, returning `{pane_id, cols, rows, text}`
(`routes.rs:1021-1026`). **Freshness ~100 ms** after output settles — the term debounces the push
(`term/lib/main.dart:1290`).

**It is not a `cols × rows` grid.** Despite reporting `cols`/`rows`, the text is the viewport
**plus up to 200 lines of scrollback** (`term/lib/main.dart:47`, `_kShipScreenLines = 200`, via
`serializeRecent`, `term/lib/src/screen_serializer.dart:39`). Measured: `cols=100 rows=76` but
**199 lines / 9,740 bytes**, 10,646 bytes for the response. A tile wanting ten legible lines pays
for two hundred.

**A caller cannot tell it moved.** The response is exactly `["cols","pane_id","rows","text"]` —
no `seq`, no timestamp, no etag. A polling tile must re-download all 10 KB and diff the text.

**For a headless pane it is not a screen at all** — it is a synthesized transcript
(`broker/src/routes.rs:1016-1017`, `crate::headless::transcript_from_pane`).

---

## 2. Is it reachable for a DOCKED SHIP's panes? — No

| surface | pane routes |
|---|---|
| broker (local) | `/panes/:id/screen` ✅ (`broker/src/routes.rs:62`) |
| **bridge — what a console talks to** | `scrollback`, `input`, `control` only (`bridge/src/main.rs:343-345`) — **no screen** |
| console → ship | `/api/identity`, `/api/summary`, `/api/panes`, `/api/panes/:id/{input,control,paused,scrollback}`, `/api/questions/:id/answer`, `/api/usage`, `/api/slots`, `/api/pairing/clients/active` |

The only `/screen` strings in `bridge/src/` are its internal client (`bridge/src/broker.rs:174`)
and a doc comment. It reaches the console **only on the degraded path**: `mono_fallback`
(`bridge/src/fanout.rs:600`) paints the text and fans it as a `snap`, but that runs only when the
colour WS is unavailable (`fanout.rs:544-548`).

### A real bug, found on the way — the console's `lines` parameter is silently dropped

The console asks for a bounded scrollback:

```rust
// flagbridge/src/bridge_adapter.rs:777
.query(&[("lines", lines)])
```

The bridge takes no `Query` extractor and proxies a bare path, discarding it:

```rust
// bridge/src/main.rs:712
async fn api_scrollback(State(state): State<AppState>, Path(id): Path<String>) -> Response {
    broker::proxy_get(&state, &format!("/panes/{id}/scrollback")).await
}
```

…while the broker would have honoured it (`broker/src/routes.rs:1042`, `q.lines.unwrap_or(200)`).
**So a console tile always receives 200 lines no matter what it requests.** Worth fixing on its
own merits; it also means "just poll a shorter scrollback" is not available today.

---

## 3. The real cost difference — measured

Steady state, taken read-only against the live services:

| path | steady | note |
|---|---|---|
| XO tile, console→browser WS | **3,066 B/s** | measured on the real tile socket |
| text poll @ 2 s | 5,323 B/s | 10,646 B per response |
| text poll @ 5 s | 2,129 B/s | no longer "real time" |

**Opening frame: 349,601 bytes per tile**, measured. Six tiles ≈ **2.1 MB** in one burst per page
load, and it is re-paid on every reconnect. Nothing is compressed: `tower-http` appears only in
the broker with the `trace` feature; neither `flagbridge` nor `bridge` depends on it, and there is
no permessage-deflate.

**The hop that actually costs money is already sunk.** `run_ship` subscribes with
`adapter.subscribe(&[])` (`flagbridge/src/server.rs:2238`) — every pane of every docked ship,
always, whether or not a tile is open. So a WS tile adds **zero** bytes over the remote link,
while a polled tile issues a fresh proxied HTTP GET **to the ship** per tile per poll. On the
remote hop the socket is free and the poll is not.

---

## 4. What a text grid loses

`_serializeRows` (`term/lib/src/screen_serializer.dart:49`) reads only the code point and width
of each cell — it never touches colour or attributes.

**Lost:** all colour and SGR styling (bold, underline, inverse); cursor position and visibility;
in-band escape sequences; and the live-arriving quality — a poll shows a new still frame.

**Kept:** 200 lines of history (*more* than a viewport), `cols`/`rows`, and blank cells painted as
spaces so word boundaries survive.

**This is an operator decision, not an implementation detail.** A NOSTROMO pane uses colour to
carry meaning; a monochrome wall is a visible downgrade the operator should choose deliberately.

---

## The recommendation

**Keep terminal sockets for the XO. Render transcripts for headless crew. Fix the socket COUNT.**

The console already holds **one broadcast per ship carrying every pane's chunks** — `PaneScreens`
is documented as exactly that (`flagbridge/src/screen.rs:29-30`) — and `ship_terminal_ws`
subscribes to it, keeps the chunks matching `?pane=`, and **throws the rest away**:

```rust
// flagbridge/src/server.rs:2953-2960
Ok(chunk) if chunk.pane_id == pane => { … }
Ok(_) => {} // a chunk for another pane — ignore
```

So S ships × C panes opens S×C sockets that each receive the whole ship's traffic and discard
most of it — and tokio's broadcast wakes every one of them for every chunk. **One socket per
SHIP gives S sockets instead of S×C**, needs no ship-side change, and preserves colour
identically. `PaneChunk` already carries `pane_id` (`flagbridge/src/screen.rs:21-27`) and the
emitted frame already carries `"id"`, so no new field is needed.

**The pattern is already proven one level down**: the bridge's own `/ws` is documented as "one
multiplexed WS per browser" (`bridge/src/fanout.rs:620`), and its viewer opens exactly one socket
and routes on `m.id` (`bridge/viewer/assets/app.js:282-284`).

**But multiplexing removes an escape valve, so one thing is a PRECONDITION, not a follow-up:**

> Today a non-matching chunk is discarded with no `await`, so the receiver drains at full speed.
> Multiplexed, every chunk goes through `socket.send().await`, so the socket drains at *client*
> speed and lag becomes far likelier — and the `Lagged` arm discards silently with **no resync**
> (`flagbridge/src/server.rs:2961`). One background-tabbed viewer would then leave an
> unrecoverable hole in **every** pane on that socket. Adopt the bridge's behaviour first:
> `Lagged => send_initial` (`bridge/src/fanout.rs:697-701`).

Ordered for w1:

1. **Branch on `headless`** — transcript for crew, terminal for the XO. Five of six tiles depend
   on it. `bridge/viewer/assets/app.js:226,234` is the working precedent.
2. **Fix `Lagged` to resync** (`server.rs:2961`). Precondition for step 3.
3. **Multiplex the console's ship socket** — one per ship, all panes. This is the S×C fix.
4. **Subscribe BEFORE sending the opening tail.** Today the handler reads the tail, awaits a send,
   and only then subscribes (`server.rs:2944-2949`) — chunks in that window are lost with no
   resync, and sending N tails first would widen the race N-fold. Free to fix; snapshot semantics
   make a duplicate harmless.
5. **Cap the opening tail for tiles** (e.g. `?tail=<bytes>`). 349,601 bytes × N is the single
   largest cost in the design, and the tail is already a bounded deque — this is a slice.
6. **Do not add a bridge screen passthrough for tiles.** New surface that costs more than what it
   replaces. (It remains right for a *headless* pane's transcript, which has no terminal at all.)

Two notes for whoever implements step 3: `PaneScreens` cannot enumerate its own panes (`tails` is
private, `screen.rs:31`; only `push`/`tail`/`subscribe` are public), so the opening frame needs a
new method or the ship roster. And a single `send().await` loop introduces head-of-line blocking
that today's independent per-pane sockets do not have.

---

## What I could not establish

- **Browser rendering cost of N simultaneous xterm instances.** ⚠️ **Inference, not measurement**
  — nothing in this repo bounds it. If it binds before bandwidth does, the calculus changes and a
  cheap text/transcript tile becomes attractive for *rendering* reasons alone.
- **Whether the headless split holds across the whole fleet.** I confirmed 5-of-6 on the one
  currently docked ship and 6-of-7 on this box's own broker. Other ships may differ; the tile must
  branch on the flag, not on an assumption about the ratio.
- **The 3,066 B/s XO figure is one 8-second window** on one pane of one ship. It is the right
  order of magnitude, not a budget.
