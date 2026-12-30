# NOSTROMO Observer

NOSTROMO tracks concurrent coding sessions and coordinates work across terminals. The observer turns hook events into a live view of each session. A separate broker can start workers, read terminal output and send input. The fleet console brings questions and alerts from multiple brokers into one inbox.

**Start with the [offline example](examples/observer/).** It runs three simulated sessions on your machine. You can trigger a permission request, retry the same event and see why only one alert appears. It uses a temporary SQLite database and a loopback web viewer. No account, terminal session or API key is required.

```sh
cargo run --locked --manifest-path examples/observer/Cargo.toml
```

Open the loopback address printed by the observer and choose **Start example**. Use **Retry last event**, then **Resume checks**. Stop with Ctrl+C. The [walkthrough](examples/observer/README.md) explains the events, the database and what the demo leaves out.

## How the application fits together

| Layer | Entry points | What to follow |
| --- | --- | --- |
| Observation | [Rust daemon](backend/src/) · [Flutter dashboard](app/lib/) | Hook ingestion, persistent event history, session state, WebSocket updates and alert acknowledgement |
| Terminal control | [Broker](broker/src/) · [Terminal](term/lib/) · [Headless worker](nostromo-headless/src/) | Pseudoterminal ownership, pane registration, worker lifecycle, request routing and the account selection policy |
| Remote viewing | [Bridge](bridge/src/) · [Web client](bridge/viewer/) | Authenticated access to one broker, initial snapshots, incremental screen updates and reconnection |
| Fleet coordination | [Flag Bridge](flagbridge/src/) · [Console](flagbridge/viewer/) | Peer connections, question reconciliation, acknowledgements and an operator view across machines |
| Shared protocols | [Console authentication](console-auth/src/) · [Wire format](nostromo-wire/src/) · [Messaging](nostromo-slack/src/) | Pairing and session boundaries, wire compatibility and the adapter for optional notifications |
| Automation | [Tools](bin/) · [Operating boundaries](docs/tooling.md) | Test harnesses, release checks, recovery and deployment logic |

The [backend](backend/) and [offline example](examples/observer/) are separate Rust crates. The example binds to loopback, creates a disposable database and has no terminal control channel. The service and desktop entry points require explicit opt-in. The original startup instructions assume private configuration. Read the [security notes](SECURITY.md) before considering an integration test.

## Research and engineering records

- [Field survey and corrections](RESEARCH.md) compares agent managers against a specific operating model. The candidate index covers 181 projects, with 22 examined in depth. Read the dated methodology and corrections alongside the conclusions.
- [Observer design](PLAN.md) lays out ingestion, replay, locking and failure recovery. The [backlog regression](backend/tests/serve_binds_under_backlog.rs) checks that health requests can be served while queued events are replayed.
- [Fleet architecture](ARCHITECTURE.md) and [question delivery research](PLANS/nostromo-flag-bridge/research/question-tool-next-gen.md) describe how questions from different sessions reach a single console.
- The [research index](docs/README.md) connects plans, evidence, mockups and technical extracts. The [original overview](ORIGINAL-README.md) records the historical setup.

See [verification](docs/verification.md) for reproducible checks and [development history](docs/history.md) for the preserved timeline, exclusions and earlier offline edition.

## Publication notes

Rob Linton maintains this edition. The [MIT licence](LICENSE) covers the first-party software. Read the [third-party notices](THIRD_PARTY.md) before redistributing the viewer or its fonts.

The [brochure](BROCHURE.md) and [datasheet](DATASHEET.html) describe the original single-operator installation. Their references to internal use record how the system was used at the time. The original limits on the measurements and supported agents still apply. For an isolated evaluation, use the walkthrough above and keep live integrations disabled as described in [SECURITY.md](SECURITY.md).
