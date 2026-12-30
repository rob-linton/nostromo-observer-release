# Event walkthrough

From the `examples/observer/` directory, start the local service in one terminal.

```sh
cargo run --locked -- --port 8787
```

Open <http://127.0.0.1:8787/> to see the updates. The empty viewer can receive events before the example starts. Use another terminal for the following commands.

```sh
base=http://127.0.0.1:8787
event='{"session_id":"demo-api","cwd":"/example/api","hook_event_name":"Notification","notification_kind":"permission_prompt","_ts":1800000012.0}'
for attempt in 1 2; do
  curl -fsS -H 'Content-Type: application/json' -d "$event" "$base/event"
done
curl -fsS "$base/state"
curl -fsS "$base/sessions/demo-api/events"
curl -fsS "$base/alerts?unacknowledged=1"
```

The state is `waiting_input`. There is one stored event and one open alert for `demo-api`. Reusing the same timestamp matters. When `_ts` is absent the server assigns the arrival time, so two requests can produce separate records.

```sh
curl -fsS -H 'Content-Type: application/json' \
  -d '{"session_id":"demo-api","cwd":"/example/api","hook_event_name":"UserPromptSubmit","_ts":1800000013.0}' \
  "$base/event"
curl -fsS "$base/state"
curl -fsS "$base/alerts?unacknowledged=1"
```

The state changes to `busy_thinking` and the waiting alert clears. The event name is sufficient. No prompt content is needed.

## Data flow

```text
POST /event
    │
    ├── Project onto metadata, deduplicate and commit to SQLite
    ├── Derive per-session state and reconcile alerts
    └── Publish to WebSocket subscribers
                  │
                  └── Viewer refreshes /state and /alerts

Fallback files in a test directory
    └── Background replay → state updates → one resync notification
```

| Endpoint | Behavior |
| --- | --- |
| `GET /healthz` | Liveness and last event ingestion time. |
| `POST /event` | JSON object with a session ID and hook name. The body limit is 256 KiB. Accepted events and duplicate retries return HTTP 202. |
| `GET /sessions` and `GET /sessions/{id}` | Session metadata and timestamps. |
| `GET /sessions/{id}/events` | Ordered event history. Supports `since_id` and `limit`. |
| `GET /state` | Session list with derived state. |
| `GET /alerts?unacknowledged=1` | Open alerts. Omit the query for the latest 200 alerts. |
| `POST /alerts/{id}/ack` | Acknowledge an alert without changing the session state. |
| `GET /ws` | WebSocket upgrade, initial snapshot and live messages. Respond to application-level ping with `{"type":"pong"}`. |

A tool start and finish should share a `tool_use_id`. A notification with `notification_kind` set to `permission_prompt` raises a waiting alert. A `Stop` event with `is_error` set to true reports an error. A `SessionEnd` event closes the session.

## Failure handling and limits

- An event insert and the session projection share a transaction. A late replay record can extend the start time without moving the latest event backwards. Alert decisions and broadcasts happen after that transaction. A process crash between these steps can leave a missing notification.
- Each WebSocket client subscribes before its snapshot is read. The snapshot includes a high-water event ID. A subscriber may see an event already reflected in the snapshot. Consumers should deduplicate by event ID and refresh after `resync`.
- The observer uses a 50-event window per session. A long-running tool can fall out of that window. A state transition reflects the latest data available to the server when computed.
- Every run uses disposable storage. The background replay mechanism is exercised with synthetic files in isolated tests. The executable does not import existing sessions. The test replay path ignores symlinks and retains a file after any read, parse or ingestion failure. A forced termination can leave a temporary directory behind.
- Project labels are derived from the last path component using either slash convention. Session IDs, hook names, tool names, tool IDs and notification kinds remain visible. Use synthetic values. Other local processes can reach the server, and there are no remote access controls or quotas. Do not forward the port.
- The viewer keeps the ten most recent event broadcasts in memory. Its live feed starts again on a page refresh. The current sessions and unacknowledged alerts come from the service.

The [standalone tests](../tests/standalone.rs) cover malformed input, origin checks, metadata projection, rollback and late replay. The [WebSocket test](../tests/ws_integration.rs) exercises a real loopback client.
