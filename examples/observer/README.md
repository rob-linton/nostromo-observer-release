# Nostromo Observer

**Which session needs attention?** A Rust service turns events from simultaneous coding sessions into a live view of work in progress. It stores session metadata in SQLite, calculates state from recent events and sends alerts over WebSockets.

The example uses three simulated sessions. It needs no API key, coding assistant, cloud account or external database. The observer has no terminal control channel.

## Try the example

Use macOS or Linux with a current stable Rust toolchain, Cargo and a C compiler. On Linux, install the OpenSSL development headers and pkg-config for the HTTP integration tests. Run all Cargo commands on this page from the `examples/observer/` directory.

```sh
cargo run --locked
```

Open the printed `http://127.0.0.1:PORT/` address. Cargo downloads the locked dependencies on first build. The viewer and its assets run locally.

1. Select **Start example**. The indexer starts a search, the web session thinks, and checks waits for permission.
2. Select **Retry last event**. The checks event keeps its ID and the alert count stays at one.
3. Select **Resume checks**. The waiting alert closes as the session resumes.
4. Finish the search, complete the web task and acknowledge its completion. Simulate a failure, then end the sessions.

Stop with **Ctrl+C** to remove the temporary database. For manual HTTP examples, use `cargo run --locked -- --port 8787` and follow the [event walkthrough](docs/protocol.md).

## A startup failure that changed the design

In May 2026, the original observer accumulated about 1,400 fallback files totaling 108 MB. It drained the backlog before listening for events. Producers kept adding files while the port was unavailable, so startup could fail to catch up.

The service now binds first and replays in the background. During replay, it stores events without firing old alerts. A single resync message tells connected viewers to fetch current state. The [regression test](tests/serve_binds_under_backlog.rs) preloads 50 synthetic files and places a 500 ms timeout around a loopback health request. This checks a local failure mode. It provides no production latency guarantee.

```sh
cargo test --locked --test serve_binds_under_backlog
cargo test --locked --test ws_integration
cargo test --locked
```

## Implementation

| Area | Design decision |
| --- | --- |
| [Ingestion](src/ingest.rs) | Project each input onto known metadata. Commit the event and its session row together so failed writes remain retryable. |
| [Session state](src/state.rs) | Examine up to 50 recent events, matching tool starts and completions by ID. A blocking question produces a waiting state. |
| [Alerts](src/alerts.rs) | Suppress the same alert kind for 30 seconds per session. Close outstanding alerts when a session leaves the triggering state. |
| [Live updates](src/ws.rs) | Subscribe before reading the initial snapshot. Request resynchronization if a receiver falls behind. |
| [Local viewer](viewer/index.html) | Submit synthetic events to the same HTTP endpoint that a local producer would use. Refresh session and alert views from the service. |

## Boundaries

This is a local, single-user example. The process listens on IPv4 loopback and uses a new temporary database for each run. No hook installer, prompt logger or transcript reader is included in the current application. The viewer accepts synthetic input and displays session identifiers, project labels and tool metadata. Use fictional values on a trusted machine. The API has no user authentication.

Read the [architecture notes and limitations](docs/protocol.md) and [history of the extraction](docs/history.md) before extending it. The observer history starts on **20 April 2026**. The standalone viewer, reduced data model and additional tests were added later.
