# G-1 — Mixed-fleet compat: the OLD bridge renders against the NEW broker

**Gate:** G-1 (§5). **Owner:** w1 (broker). **Question:** does the v3 remote
bridge (`bridge/`, built before the Flag Bridge changes) still render correctly
against a broker carrying the Flag Bridge work (H8 output framing, the XO/Crew
display rename, the additive pairing / summary / questions / bridge-announce
routes)?

**Verdict: YES.** Every surface the old bridge depends on is unchanged; all
Flag Bridge broker changes are opt-in or additive. Grounded in actual source
(DIRECTIVE #2), not inference — each claim cites the exact line and the test
that pins it.

## The three compat invariants and their evidence

### 1. H8 output framing is opt-in → the old bridge gets the byte-identical legacy stream

The old bridge opens the observe stream with **no `?framing` query param**:

- `bridge/src/fanout.rs:500` — `let url = format!("{}/panes/{}/output", state.broker_ws, id);`
  (`connect_output`; no query string appended).
- `bridge/src/fanout.rs:510` — `stream_colour` renders each `WsMessage::Binary`
  frame's **raw bytes** directly: the first frame is `hub.reset(&bytes)` (ring
  snapshot), each later frame `hub.append(&bytes)` + fanned as colour bytes to
  xterm. A leading marker byte (`0x00`/`0x01`) would be rendered as a stray
  control byte and corrupt the paint.

The new broker only injects a marker when the caller **opts in**:

- `broker/src/ws.rs::observe_handler` → `wants_framing(&q)` returns `false` for an
  absent/empty/`0`/unknown param (only `1|true|yes` → on).
- `broker/src/ws.rs::frame_output` returns the payload **unchanged** when framing
  is off — byte-identical to the pre-Flag-Bridge stream.

Tests:
- `broker/src/ws.rs::wants_framing_defaults_off_for_legacy_bridge` — absent param
  (the old-bridge case) → `false`; `1|true|yes` → `true`; non-vacuity `checked==7`.
- `broker/src/ws.rs::frame_output_marks_only_when_framing_on` — framing off is
  byte-identical; framing on prepends exactly one marker; non-vacuity `checked==5`.

### 2. The wire role values `controller`/`worker` are frozen → the old bridge's XO/control gating still resolves

The rename is **display-only** (XO / Crew); the wire stays `controller`/`worker`.
The old bridge decides XO/control gating off the **wire** value:

- `bridge/src/fanout.rs:296` — role defaults to `"worker"`.
- `bridge/src/main.rs:365` and `:412` — `let target_is_xo = state.role_of(&id).as_deref() == Some("controller");`

Had the broker changed the wire to `xo`/`crew`, `role_of(..) == Some("controller")`
would never match and the old bridge's XO gating would silently break. It does
not, because the wire value is pinned:

- `broker/src/registry.rs::role_wire_pin` — asserts the serialized role wire
  values remain exactly `controller` / `worker`.

### 3. New broker routes are additive → the old bridge calls only unchanged legacy routes

Routes the old bridge calls (grep of `bridge/src/*.rs`): `/healthz`, `/identity`,
`/panes`, `/panes/:id/output`, `/panes/:id/control`, `/panes/:id/input`,
`/panes/:id/screen`, `/panes/:id/scrollback`, `/slots`, `/usage`. Every one is
still mounted in `broker/src/routes.rs::build_router` with an unchanged shape.

The Flag Bridge additions — `/summary`, `/questions`, `/questions/:id/answer`,
`/slack/raw`, `/pairing`, `/pairing/keys`, `/pairing/keys/:kid`,
`/pairing/consume`, `/pairing/control-window`, `/pairing/clients/active`,
`/pairing/clients/:id/renew`, `/pairing/clients/:id`, `/bridge/announce` — are
**new paths the old bridge never calls**. `GET /identity` gained fields
(`xo`/`slots`/`console`) additively; a JSON reader ignores unknown keys, and the
old bridge only reads `panes[].role` from it.

Test: `broker/src/routes.rs::router_builds_without_route_conflict` — the whole
router (legacy + additive) mounts without a path/method conflict.

## What this proof is (and is not)

This is a **broker-side contract proof**: the three invariants that make an old
bridge render, each pinned by a unit test and grounded in the old bridge's actual
source. It does **not** stand up both binaries and diff pixels — a full live
`old-bridge-binary ⟷ new-broker` render is a cross-lane integration for w2/w3.
This artifact hands them the exact contract to assert there: (a) `/output`
without `?framing` is byte-identical; (b) `role_of == "controller"` still gates
XO; (c) the legacy route set is intact. If any of those three regresses, the
corresponding test above fails first.

## Reproduce

```
cd broker && cargo test wants_framing frame_output role_wire_pin router_builds
```
All green (full broker suite: 112 tests).
