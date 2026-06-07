# Historical architecture notes

These selected passages describe the design at this revision. They are quoted for reference. Operating instructions and private records are excluded.

## Event flow and recovery

~~~~text
1. Claude Code fires a hook → POSTs to `/event?hook=<Name>` (or writes `~/.observer/events.jsonl.$$` if the daemon is down — drained on boot by `app.rs::replay_jsonl_fallback_in`, which runs in a **background task spawned _after_ HTTP bind**. Do not move it back to synchronous startup: a large backlog will livelock the daemon, since it can't bind while replay is running and hooks keep adding new fallback files faster than replay drains them. Replay-sourced ingests skip alert-fire + WS broadcasts via `IngestSource::Replay`; a single `WsMsg::Resync` is broadcast at end-of-drain so any client connected mid-replay refetches via REST.).
2. `ingest.rs` canonicalizes the body, dedupes via BLAKE3 of canonical JSON, writes to `events` and upserts `sessions`.
3. Per-session `Arc<Mutex<SessionMeta>>` in `AppState::session_meta: DashMap<SessionId, ...>` serializes compute+alert+broadcast so concurrent ingests can't double-alert. **Evicted** when a session reaches terminal `Ended` (on `SessionEnd`), plus an idle sweep (`ingest::sweep_stale_session_meta`, every 10 min, 1 h `SESSION_META_TTL_SECS`) for sessions that never fire `SessionEnd` (e.g. VS Code) — without this the map grew unbounded for the daemon's lifetime. `SessionMeta.last_touch_unix` (wall-clock) drives the sweep.
4. `state.rs::compute_state` re-derives the session state (machine documented in `PLAN.md §2`). Queries use `ORDER BY ts DESC, id DESC` for clock-skew safety.
5. `alerts.rs` may create a persisted `alerts` row (`waiting_input` / `error` / `idle_after_wait` with ≥5 min busy threshold, 30 s debounce, auto-ack on state-leave).
6. `ws.rs` broadcasts state + alerts. Subscribe-first ordering: client subscribes, then gets snapshot + `high_water_id` + `unack_alerts`, then lives on deltas. `RecvError::Lagged` triggers a `resync` message so the client re-fetches via REST.
~~~~

## Backend API

~~~~text
- `GET  /healthz`, `/sessions`, `/sessions/:id`, `/sessions/:id/events`, `/sessions/:id/prompts?limit=5`
- `GET  /state`                                    — snapshot with per-session computed state
- `GET  /alerts?unacknowledged=1`
- `POST /alerts/:id/ack`, `POST /sessions/:id/surface`
- `GET  /ws`                                       — subscribe-first protocol above

256 KB request body limit via `tower_http::limit::RequestBodyLimitLayer`. Non-object JSON body → 400. Valid body → 202.
~~~~

## Persistence

~~~~text
`~/.observer/events.db` (SQLite WAL), schema in `backend/migrations/0001_init.sql`. Tables: `events`, `sessions`, `summaries`, `alerts`. DB file, `-wal`, `-shm` are chmod `0600` + `umask(0o077)` — see `db::harden_umask`.
~~~~

## Desktop application structure

~~~~text
- `data/` — `api_client.dart` (dio), `ws_client.dart` (exponential backoff+jitter 1s→30s, `high_water_id` guard, `resync` handler), `models/` (hand-written, no codegen yet).
- `state/` — Riverpod providers; `SessionsNotifier` is the single source of truth for card UI. Bootstraps from WS snapshot, then applies incremental deltas.
- `ui/` — `shell.dart` (toolbar + connection dot + mute toggle), `session_stack.dart`, `session_card.dart`, `alert_service.dart` (plays `Tink.aiff` / `Glass.aiff` / `Sosumi.aiff` via `audioplayers`).
- `main.dart` — restores window bounds clamped to a visible display (external monitor could be gone since last run).
- `AppLifecycleState.resumed` → `WsClient.forceReconnect()` on laptop-sleep wake.
~~~~

## Alerts

~~~~text
- Ring once per state *entry*, debounced 30 s, auto-ack when the session leaves that state.
- `idle_after_wait` only fires when the session was busy ≥5 min — short turns must NOT ring (too noisy).
- Tapping a pulsing card acks every alert on that session (pulse stops).
~~~~

## Terminal broker and PTY transport

~~~~text
Each `term` instance forks a pty, spawns `claude` inside it, and bridges three streams: pty bytes go to both the visible xterm.dart widget and the broker (via WebSocket); user keystrokes go from the widget to the pty; broker-injected keystrokes (from `send_input` / `send_control` / `publish_bus_event`) also go to the pty. The broker keeps per-pane in-memory state (raw byte ring + plain-text-line ring + current viewport snapshot + cols/rows/ready/paused/user_active + a bus-event queue + `last_bus_ack_id`) and exposes it via HTTP + MCP. The controller is itself a Claude Code session running in a `role=controller` term window, talking to the broker over MCP. `/tick` reads the screens, decides per-pane actions (idle_prompt→continue, busy_stuck→three-stage handler, drifting→escalate, etc.), and writes one JSONL row per pane per tick to `reports/orchestrator/orchestrator-YYYY-MM-DD.jsonl`.
~~~~
