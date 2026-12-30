# Build and verification

Run commands from the repository root on macOS or Linux. Use stable Rust, Cargo and a C compiler. For the browser tests use Node.js 22 or later. The two desktop packages use Flutter with Dart 3.11.4 or later in the 3.x series. The [dashboard](../app/README.md) and [terminal](../term/README.md) have separate platform requirements.

## Rust and browser checks

```sh
cargo fmt --manifest-path backend/Cargo.toml --check
cargo clippy --locked --manifest-path backend/Cargo.toml --all-targets -- -D warnings
cargo test --locked --manifest-path backend/Cargo.toml
for package in broker bridge flagbridge console-auth nostromo-wire nostromo-headless nostromo-slack
do
    cargo check --locked --manifest-path "$package/Cargo.toml" --all-targets || exit 1
done
A11Y_STRICT=1 node --test flagbridge/viewer/test/*.test.mjs
```

Cargo uses separate lockfiles. Keep the relative paths of the sibling packages intact. Add `--offline` when all dependencies are cached.

## Desktop checks

```sh
(cd app && flutter pub get && flutter test --no-pub)
(cd term && flutter pub get && flutter test --no-pub)
```

## Evidence from the review

The local checks on 30 December 2026 covered 36 observer tests, 234 viewer tests with strict accessibility checks, a focused set of 21 dashboard and 101 terminal tests, and compilation of all eight Rust packages including their test targets. Focused broker tests checked disabled account commands, synthetic identity and placeholder redaction. No live account, remote deployment, installed graphical application, real worker or production pairing was used. Compile checks alone do not establish correct runtime behavior for the complete distributed system.
