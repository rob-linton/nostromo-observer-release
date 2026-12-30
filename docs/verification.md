# Verification

Run commands from the repository root with a stable Rust toolchain, Cargo and a C compiler. Linux builds also need pkg-config, OpenSSL headers and the usual native build tools. Cargo downloads locked dependencies on the first build. Leave the live opt-ins unset. Node 22 or newer is suitable for the viewer tests. Use a Git checkout so the viewer provenance test can exercise commit identification.

## Rust

```sh
export CARGO_TARGET_DIR="$PWD/target"
for crate in backend broker bridge flagbridge console-auth nostromo-headless nostromo-wire nostromo-slack
do
  cargo check --locked --manifest-path "$crate/Cargo.toml" --all-targets || exit 1
done
cargo test --locked --manifest-path backend/Cargo.toml
cargo test --locked --manifest-path examples/observer/Cargo.toml
cargo test --locked --manifest-path broker/Cargo.toml usage::tests::parses_synthetic_
cargo test --locked --manifest-path flagbridge/Cargo.toml --lib pty_derivation_
cargo test --locked --manifest-path flagbridge/Cargo.toml --test flagxo_confinement
```

The observer suite exercises ingestion, deduplication, state changes, replay and a live WebSocket on loopback. The original fallback incident and the time bound used by the regression test are explained in the [example notes](../examples/observer/README.md). Fleet tests use a generated screen redraw and check the worker tool restrictions. The account parser tests use fictitious records.

## Fleet viewer

```sh
A11Y_STRICT=1 node --test flagbridge/viewer/test/*.test.mjs
```

These tests cover the served assets, keyboard and accessibility contracts, console behavior, protocol examples and design comparison tooling. They do not measure a real browser under load.

## Flutter

Both [dashboard](../app/) and [terminal](../term/) lockfiles were checked with Flutter 3.44.2 and Dart 3.12.2. A different Flutter SDK can pin different transitive versions. With the matching SDK, use `flutter pub get --enforce-lockfile` to check the committed resolution. Run the unit and widget tests with the live opt-in unset. Each client has a startup test for the disconnected default.

```sh
for client in app term
do
  (cd "$client" && flutter pub get && flutter analyze --no-pub && flutter test --no-pub) || exit 1
done
```

The checks avoid host provisioning, live terminal capture, account switching, paid model calls, external messaging and deployment. Historical integration probes have broader effects. See the [security notes](../SECURITY.md).
