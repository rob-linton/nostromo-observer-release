# Local terminal broker

The broker coordinates registered terminal panes over HTTP, WebSocket and MCP.
It keeps the pane registry, guarded input and control, event bus, layouts,
worker slots, local question inbox, pairing and headless transcript parsing.

## Check the source

From this directory, with Rust and the two sibling crates present, run
`cargo check --locked --tests`. Add `--offline` if the dependencies are cached.
The build accepts an optional hexadecimal `BROKER_GIT_SHA` and otherwise reports
`unknown` for the revision.

## Isolated local review

For a fresh local instance on a Unix host, run the following from this directory.

```sh
OBSERVER_TERM_DIR="$(mktemp -d)" &&
  export OBSERVER_TERM_DIR &&
  BROKER_BIND=127.0.0.1:8910 NOSTROMO_CALLSIGN=DEMO OBSERVER_ALLOW_WORKERS=0 cargo run --locked
```

Open [the local health endpoint](http://127.0.0.1:8910/healthz) to check
readiness. Stop the broker with Ctrl+C. The example leaves the temporary state
directory in place. Keep its contents private. They can include authorization
tokens, pairing material, question text and logs.

The temporary directory above is for standalone checks. The web bridge can
share it by setting the same `OBSERVER_TERM_DIR`. The [desktop terminal](../term/README.md)
always uses `~/.observer-term-review`. To connect it, start a new broker in a
dedicated test account with `OBSERVER_TERM_DIR` unset and use the same account
for the terminal. The broker accepts loopback binds only.
The authenticated `/identity` endpoint reports a synthetic login and hostname.
The health response uses a process-local instance ID. It changes on restart. Connected terminals can receive commands, so use test panes for review.

## Scope

- The local inbox retries pending questions every 20 seconds. A callsign is
  required to assign a question ID. No chat service is connected.
- `GET /usage` and the WebSocket usage feed return an empty account list.
  The broker has no OAuth reader, account switching or token import.
- Broker worker launches and the shared headless driver require explicit
  `OBSERVER_ALLOW_WORKERS=1`. The headless probe can then start a real
  `claude` process using the caller's environment and incur charges. The
  driver preserves CLI permission checks and cannot answer interactive
  approval prompts, so a turn may stall or fail.
