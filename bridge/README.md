# Remote Bridge

`nostromo-bridge` serves the single-broker browser viewer. It relays terminal output and headless transcripts to authenticated browsers. Depending on session scope and the broker's controls, an operator can also send input to a worker or controller.

## Build and inspect

From the repository root with a current Rust toolchain, run

```sh
cargo check --locked --manifest-path bridge/Cargo.toml --tests
cargo build --locked --manifest-path bridge/Cargo.toml --bin nostromo-bridge
```

These commands compile the code without starting the bridge or the broker. Viewer files are bundled in release builds. Keep the sibling `console-auth` crate in place.

## Local configuration

The binary reads its process environment. This copy includes no operator credentials or startup scripts.

| Variable | Behavior |
| --- | --- |
| `BRIDGE_PASS` | Required. Supply a unique password through the process environment. |
| `BRIDGE_USER` | Defaults to `captain`. |
| `BRIDGE_BIND` | Defaults to `127.0.0.1:8911`. Off-loopback binds require a working broker TLS identity. |
| `OBSERVER_TERM_DIR` | Defaults to `~/.observer-term-review`. Must match the broker's state directory. |
| `BROKER_HTTP` | Defaults to `http://127.0.0.1:8910`. The WebSocket endpoint follows this value unless `BROKER_WS` is supplied. |
| `BRIDGE_COOKIE_SCOPE` | Defaults to `view` even on loopback. Set `control` only to allow interactive worker input. |

Start a dedicated local broker before running the viewer. The bridge reads the broker's `token`, `bridge.token` and console identity from its state directory. Only the first token is required at startup. Pairing requires both tokens, a usable TLS identity and a reachable endpoint. A loopback bind does not advertise an endpoint unless `BRIDGE_ADVERTISE` is supplied. If TLS is unavailable, the bridge can serve HTTP on loopback. TLS sessions use secure cookies.

Use a fresh state directory and a local test broker. Running the bridge against an existing broker can expose terminal content and enable interactive control. The broker's bearer token remains on the server. See the [fleet console](../flagbridge/README.md) for multi-broker viewing.
