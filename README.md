# NOSTROMO

**What happens when several coding sessions need attention at once?** NOSTROMO tracks session state, surfaces questions and gives an operator a terminal and a browser view of running work. Its Rust services cover event ingestion, terminal coordination, session recovery and web access. Two Flutter desktop clients show the work from different perspectives.

This edition starts with synthetic sessions. The first walkthrough needs no agent, API account, operator credentials or existing session data.

## Run the local example

Install stable Rust and a C compiler. On Linux, the integration tests also use pkg-config and OpenSSL development headers. From the repository root, run

```sh
cargo run --locked --manifest-path backend/Cargo.toml
```

Open the printed loopback address and choose **Start example**. The indexer starts a search, the web session thinks and the checks session waits for permission. **Retry last event** sends the same event a second time. The waiting session should still have a single alert. **Resume checks** clears it. Press Ctrl+C in the terminal to close the observer and remove its temporary database.

The [event walkthrough](backend/docs/protocol.md) reproduces that sequence with HTTP requests. The [desktop dashboard](app/README.md) and [terminal](term/README.md) each have an offline preview. Their build options control whether they connect to another process.

## How the application fits together

```text
Synthetic events → Observer → SQLite session state and alerts
                       └────→ Local web viewer or desktop dashboard

Desktop terminal ↔ Broker ↔ Web bridge ↔ Browser viewer
                                ↕
                          Fleet console
```

The observer handles metadata. Terminal control is a separate path with a different trust boundary. Opening the synthetic example does not start the broker or connect to a fleet.

| Component | Start reading here | What to investigate |
| --- | --- | --- |
| [Observer](backend/README.md) | [Event ingestion](backend/src/ingest.rs) | How retries, late arrivals and SQLite transactions interact. |
| [Desktop dashboard](app/README.md) | [Session state](app/lib/src/state/) | What a user sees as a session moves from work to waiting. |
| [Terminal](term/README.md) | [Client settings](term/lib/src/review_config.dart) | How the offline preview stays separate from optional live sessions. |
| [Broker](broker/README.md) | [Question handling](broker/src/questions.rs) | How pending questions survive a delayed answer. |
| [Web bridge](bridge/README.md) | [Browser authentication](bridge/src/auth.rs) | Where view access ends and operator input begins. |
| [Fleet console](flagbridge/README.md) | [Viewer](flagbridge/viewer/) | How the console presents several paired brokers and their open questions. |

Supporting Rust packages cover [authorization](console-auth/), [pairing](nostromo-wire/), [headless worker events](nostromo-headless/) and the [optional messaging adapter](nostromo-slack/).

## A failure worth reproducing

In May 2026, about 1,400 queued files totalling 108 MB accumulated before startup. The observer replayed pending events before binding its listener. New work kept arriving while the service was unavailable. The current version binds first and replays in the background. A [regression test](backend/tests/serve_binds_under_backlog.rs) starts with 50 synthetic files and bounds the loopback health request at 500 ms. It measures this local failure mode only.

```sh
cargo test --locked --manifest-path backend/Cargo.toml
A11Y_STRICT=1 node --test flagbridge/viewer/test/*.test.mjs
```

See [build and verification](docs/verification.md), [safety and data handling](SECURITY.md) and [how the history was prepared](docs/history.md). The current checkout is the buildable review target. Earlier revisions omit private components and may be incomplete.
