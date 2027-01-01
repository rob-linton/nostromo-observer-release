# NOSTROMO Observer

*System design and experimental results · Rob Linton*

## Introduction

When several coding sessions are running at once, the most useful thing to know is **which session needs a person, and why**. A quiet terminal might be running a long tool call, waiting for permission, recovering from a failure or simply finished. Checking each window in turn gets harder as the work spreads across machines.

NOSTROMO began as a local observer for Claude Code on 20 April 2026. It turned session events into a dashboard of work in progress. The orchestrator followed on 11 May, adding the ability to start workers and coordinate their turns. The fleet console later gave one operator a place to review questions from several hosts and send each answer back to its source.

**Try the [offline example](examples/observer/) first.** It simulates three sessions with a temporary database and a local web viewer. You can follow a permission request through the observer without connecting an account or running a coding agent.

## Design summary

Three decisions shape the system.

- **Derive state from evidence.** Keep the hook events behind each status change. A tool start and its matching completion tell the observer more than a period of silence.
- **Keep terminal control local to each host.** The terminal owns the running process. A broker knows which pane belongs to which worker and checks whether it can accept input. The observer can run independently of both.
- **Keep unanswered questions across disconnects.** The originating broker owns the question. The console keeps a durable copy and records answers awaiting delivery, so an operator can distinguish a quiet fleet from a broken connection.

## Index

1. [System architecture](#system-architecture)
2. [From a hook to a dashboard alert](#from-a-hook-to-a-dashboard-alert)
3. [Terminal ownership and worker coordination](#terminal-ownership-and-worker-coordination)
4. [Remote viewing and the fleet inbox](#remote-viewing-and-the-fleet-inbox)
5. [Performance and operating evidence](#performance-and-operating-evidence)
6. [Offline walkthrough and verification](#offline-walkthrough-and-verification)
7. [Research, history and licensing](#research-history-and-licensing)

## System architecture

The diagram follows one host. Each additional host has its own broker and bridge. A session can emit observation events independently of how its terminal is managed.

```mermaid
flowchart TB
    subgraph Host["One development host"]
        Agent["Claude Code session"] -->|Hook events| Hook["Hook emitter"]
        Hook -->|HTTP| Observer["Rust observer"]
        Hook -->|On failure| Files["JSONL backlog"]
        Files -->|Replay| Observer
        Observer --> DB[("SQLite")]
        Observer -->|Snapshot and live events| App["Flutter dashboard"]
        Agent <-->|PTY or JSON stream| Term["Flutter terminal"]
        Term <-->|Pane WebSocket| Broker["Rust broker"]
        Broker <--> Bridge["Host bridge"]
    end
    Bridge <--> Viewer["Single-host web viewer"]
    Bridge <--> Fleet["Flag Bridge console"]
    Others["Other host bridges"] <--> Fleet
    Fleet <--> Browser["Fleet web viewer"]
```

The two paths answer different questions. The [observer](backend/) follows a **session ID** across events. The [broker](broker/src/) tracks a **pane** that can receive input. A session alert can tell the operator that permission is needed. A separately raised **fleet question** has its own ID, answer and delivery history. Acknowledging an alert clears a dashboard item. It never types an answer into a terminal.

## From a hook to a dashboard alert

Consider a worker that starts a search and then requests permission to continue.

1. **Collect.** The [hook emitter](backend/src/hooks/mod.rs) reads a JSON payload. With the daemon running it attempts a local `POST /event` with a 250 ms time limit. If the daemon is unavailable or delivery fails, the emitter appends the event to a per-process JSON Lines file. This keeps an unavailable observer from holding up every subsequent tool call.
2. **Record.** The [Rust daemon](backend/src/) stores the event in SQLite and maintains a row for the session. [Ingestion](backend/src/ingest.rs) builds a key from the session ID, timestamp, hook name and canonical JSON payload. An identical retry with the original timestamp can therefore be ignored. When a producer omits the timestamp, the daemon supplies the current time and a retry can look like a new event.
3. **Interpret.** The [state calculation](backend/src/state.rs) examines up to 50 recent events. An unmatched `PreToolUse` puts the session in `BusyTool`. The matching `PostToolUse` identifies the completed call by `tool_use_id`. A permission notification can take precedence and produce `WaitingInput`. The order of these rules matters when the original tool call is still open.
4. **Notify.** [Alert rules](backend/src/alerts.rs) detect transitions into waiting, error and completion states. The default debounce interval is 30 seconds per session and alert kind. This handles repeated transitions even when the underlying events are distinct.
5. **Display.** The [WebSocket handler](backend/src/ws.rs) subscribes to live changes before it constructs the initial snapshot. Events arriving during that query can still reach the [Flutter dashboard](app/lib/). A slow receiver that falls behind the broadcast buffer gets a `resync` instruction to fetch current state.

### Recovery after an outage

On 7 May 2026 the original service accumulated about **1,400 fallback files totalling 108 MB**. Startup drained the files before opening the listener. New hook deliveries kept failing and adding files while the observer was trying to catch up.

The [server](backend/src/app.rs) now binds first and drains the backlog in the background. The replay path records historical events without firing old alerts. After replay, a resynchronisation tells connected viewers to refresh. This separates two operational milestones. A successful health check means the service can answer requests. The dashboard can still be catching up.

## Terminal ownership and worker coordination

A host has a controller, called the **XO** in the design notes, and a set of workers. The [Flutter terminal](term/lib/) starts the child process and registers its pane with the broker over a WebSocket. The controller runs in an interactive pseudoterminal (PTY). Workers default to headless Claude Code processes, with a PTY option for interactive operation.

| Mode | How the broker understands a turn | How input reaches the worker |
| --- | --- | --- |
| Interactive PTY | The terminal forwards output bytes. A bounded history supports screen reads and redraws. | The terminal writes text and control keys to the pseudoterminal. |
| Headless | The terminal forwards newline-delimited JSON. The [shared Rust driver](nostromo-headless/src/) provides event parsing, turn state and transcript rendering. | A structured message on standard input starts a turn. |

The [pane registry](broker/src/registry.rs) tracks connection state, role, readiness, pause state and recent human activity. The broker can reject an automated send while a person is typing locally or using the remote console. [Input provenance notes](docs/harness/pane-state.md) explain why a familiar prefix on a line is insufficient evidence that automation owns the unfinished text.

A controller can request a worker through the Model Context Protocol (MCP). A manual launch from the sidebar takes the same [spawn path](broker/src/spawn.rs). Both check the registered work directory, whether a worker is already running there and whether a launcher is available. The [usage module](broker/src/usage.rs) tracks account limits and includes switching logic. Automatic switching is disabled in the example configuration.

The [broker bus](broker/src/bus.rs) carries controller announcements to interactive panes. The broker assigns an ID, logs the message and queues delivery while a target is unavailable. A PTY acknowledgement confirms injection only. Acting on the message is a separate step. Headless workers need a direct turn through the input channel. The [delivery notes](docs/harness/event-delivery.md) record this distinction and the limits of queued delivery.

## Remote viewing and the fleet inbox

The [bridge](bridge/src/) connects to the local broker and keeps the broker credential on the host. The [single-host viewer](bridge/viewer/) receives multiple pane streams over one WebSocket. [Fan-out](bridge/src/fanout.rs) shares one upstream task per pane across viewers, keeps recent bytes for a new connection and can fall back to plain-text screen polling when the colour stream is unavailable.

[Flag Bridge](flagbridge/src/) connects to several such bridges. Each [docking code](nostromo-wire/src/) carries a host endpoint and a durable console credential. Treat it as a secret. The [bridge adapter](flagbridge/src/bridge_adapter.rs) pins the host's TLS identity, and [console authorisation](console-auth/src/) checks access to operations. The console derives health and attention indicators from the roster, summaries and connection state. Its [browser interface](flagbridge/viewer/) renders that model.

### Following a question across a disconnect

1. The [originating broker](broker/src/questions.rs) saves a question under an ID qualified by its host's callsign. Two hosts can each ask their first question without a collision when their callsigns differ.
2. The [fleet inbox](flagbridge/src/inbox.rs) combines questions from connected hosts. The console persists its view so a restart can recover pending work. On 6 September 2026, the earlier in-memory design showed zero open questions while a host had gone unread for **47 minutes**.
3. If the operator answers while the host is unavailable, the [answer outbox](flagbridge/src/inbox_store.rs) can hold the response on disk. The [console service](flagbridge/src/server.rs) retries delivery when the host reconnects. The queue is bounded at 200 answers with a 24-hour lifetime. Expiry and overflow are logged, so delivery remains subject to those limits.
4. The broker also has an optional [messaging adapter](nostromo-slack/src/) for questions and replies. Its [reply handler](broker/src/inbox.rs) checks the operator allowlist.

The console's own headless supervisor, [Flag XO](flagbridge/src/flagxo/), can read fleet digests and post status. Its fleet command interface explicitly refuses actions with `fleet-gate-not-passed`. The [fleet architecture](ARCHITECTURE.md) and [question delivery research](PLANS/nostromo-flag-bridge/research/question-tool-next-gen.md) include proposed extensions. The source shows which capabilities are enabled.

## Performance and operating evidence

The engineering goals are to bound the delay a hook can add, keep the observer responsive during recovery and share pane streams as viewers join. The [full observer regression](backend/tests/serve_binds_under_backlog.rs) exercises startup under a backlog. The [isolated example test](examples/observer/tests/serve_binds_under_backlog.rs) preloads **50 synthetic files** and gives a loopback health request, including the response body, **500 ms** to complete. That threshold checks one failure mode. Production latency, maximum event throughput and fleet capacity remain unbenchmarked.

The [original operating study, section 4](BROCHURE.md#4-pull-request-statistics) reports work merged on one project by a single operator and their fleet. Its figures measure volume and distribution.

| Operating period in 2026 | Calendar days | Pull requests merged |
| --- | ---: | ---: |
| Before NOSTROMO, 9 February to 19 April | 70 | 213 |
| Observer, 20 April to 10 May | 21 | 705 |
| Orchestrator, 11 May to 5 September | 118 | 5,182 |

The study counted **5,887 merges over 139 days** during the two NOSTROMO periods using GitHub merge timestamps. An independent count of squash merges on the project's main branch gave 5,862. On 62 of 128 active days, merges occurred in all four six-hour blocks.

The weekly rise began **two weeks before** the observer arrived. Neither launch produced a clear change in that trend. Pull requests vary in size, workers shared the operator's identity, and the study recorded neither operator hours nor defect rates. These figures cannot isolate the effect of NOSTROMO from running a fleet, establish a productivity multiplier or show how it compares with another supervisor.

## Offline walkthrough and verification

Use macOS or Linux with stable Rust, Cargo and a C compiler. Linux integration tests also require `pkg-config` and OpenSSL development headers. Cargo fetches locked dependencies on the first build. Leave live integrations disabled.

```sh
cargo run --locked --manifest-path examples/observer/Cargo.toml
```

Open the printed loopback address and select **Start example**. The indexer searches and the web session thinks while the session named `checks` waits for permission. Select **Retry last event** and confirm that one alert remains. Select **Resume checks** to close it. Stop with **Ctrl+C** to remove the temporary database.

The [walkthrough](examples/observer/README.md) and [protocol notes](examples/observer/docs/protocol.md) explain this separate Rust crate. It accepts synthetic metadata and has no terminal controls. The loopback viewer has no user authentication. Use fictional values on a trusted machine.

```sh
cargo test --locked --manifest-path examples/observer/Cargo.toml
```

See [verification](docs/verification.md) for the service, broker, browser and Flutter suites. The full observer can retain raw payloads, paths and tool arguments. The control services can start processes and send input. Rust services and desktop clients require explicit opt-in. Those checks provide no sandbox. Read [security and handling](SECURITY.md) and the [tooling guide](docs/tooling.md) before using the [automation scripts](bin/).

### Recovering a decision across sessions

The [decision replay example](examples/decision-replay/) uses the broker’s question store and a simulated test queue. Two queues each contain one job for the same revision. Only one contains the job requested by the outstanding answer. Run the example to see how three recovery rules handle that difference.

```sh
cargo run --locked --manifest-path examples/decision-replay/Cargo.toml
```

## Research, history and licensing

- The [field survey](RESEARCH.md) indexes 181 projects, with 22 examined in depth. Its dated methodology, corrections and source appendices qualify the comparisons.
- The [observer design](PLAN.md) and [research index](docs/README.md) trace implementation plans, delivery failures, console designs and verification records. The [original overview](ORIGINAL-README.md), [brochure](BROCHURE.md) and [datasheet](DATASHEET.html) describe the historical installation.
- The [development history](docs/history.md) documents 1,265 imported commits from 20 April to 30 December 2026 across the original branches. Parent order and author and committer timestamps are preserved. Sanitisation changed commit IDs and removed private configuration, operator records and raw sessions. Some historical instructions depend on those excluded files.

Rob Linton maintains this edition. The [MIT licence](LICENSE) covers the first-party software. The [third-party notices](THIRD_PARTY.md) list the bundled terminal components and fonts. Research excerpts and quotations retain their original attribution.
