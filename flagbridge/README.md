# Fleet console

`nostromo-flagbridge` serves a browser dashboard, an inbox and an API for paired bridges. The console starts with an empty fleet when its state directory is new. It restores saved pairings and retries pending answers on subsequent starts.

## Build and inspect

From the repository root with a current Rust toolchain, run

```sh
cargo check --locked --manifest-path flagbridge/Cargo.toml --tests
cargo build --locked --manifest-path flagbridge/Cargo.toml --bin nostromo-flagbridge
```

These commands compile the Rust code without launching a service, a browser or an AI session. The sibling `nostromo-headless` and `nostromo-slack` crates are local dependencies. Release builds embed the viewer. The test fixtures use synthetic terminal redraws and plans.

## Local configuration

Supply a unique `FLAGBRIDGE_PASS` in the process environment. The console listens on `127.0.0.1:8930` by default and generates a local TLS identity. `FLAGBRIDGE_TLS=0` permits plaintext on loopback only. `FLAGBRIDGE_BIND` overrides the listen address.

Use an empty, private `FLAGBRIDGE_DIR` for an isolated review. Its default is `~/.nostromo-flag-review`. Keep this directory outside the source tree. It can contain TLS keys, pairing credentials, answers and audit logs. Only pair a [bridge](../bridge/README.md) you control. A broker can issue a docking code through its authenticated `POST /pairing/keys` endpoint. Check the displayed endpoint, scope and fingerprint before confirming.

## Optional integrations

* The MCP and heartbeat routes stay off until `FLAGBRIDGE_MCP_TOKEN` is set. MCP can read fleet data, update the local status file and, if configured, use the Slack client. Its directive verb remains disabled.
* Slack requires **both** `OBSERVER_SLACK_ENABLED=1` and `OBSERVER_SLACK_TOKEN`. The standard client uses the public Slack Web API and never loads a token file. The pinned digest also requires `FLAGBRIDGE_FLEET_ASK` and `FLAGBRIDGE_FLEET_INFORM`. MCP posting requires `FLAGBRIDGE_FLEET_INFORM` and `FLAGBRIDGE_FLEET_BUS`. These options can send fleet data to the configured destinations. Leave them unset for local review.
* The console rejects an in-process AI driver. The separate `nostromo-flagxo` binary requires `FLAGBRIDGE_DRIVER_ENABLED=1`, `OBSERVER_ALLOW_WORKERS=1`, a dedicated absolute `FLAGBRIDGE_FLAGXO_HOME` and a separately configured CLI environment. This copy omits deployment units, installed driver profiles and operator-specific commands. The dashboard can run without them.
