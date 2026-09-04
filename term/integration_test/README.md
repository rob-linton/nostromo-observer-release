# term integration tests (S3.6)

Native end-to-end tests that drive the real term against an in-process **fake
broker** (`fake_broker.dart`). These are the term's e2e channel — preferred over
Chrome-MCP per the operator directive (2026-06-26): compiled-Dart-in-the-loop,
autonomous, and a permanent regression suite.

## Running

A `flutter_test`-device run is enough for the harness-level tests here:

```sh
cd term
flutter test integration_test/app_boot_test.dart
```

To drive the **real native app** (`-d linux` / `-d macos`), Linux needs a
display — the box already exports `DISPLAY=:2.0`, or wrap with `xvfb-run`:

```sh
# Linux, native device, with a display already present:
flutter test integration_test/app_boot_test.dart -d linux

# Linux, no display of your own:
xvfb-run -a flutter test integration_test/app_boot_test.dart -d linux
```

Build the native runner only when **no `cargo build` is running** on the box
(shared-host build budget, MASTER_PLAN §7) — `flutter test integration_test/...`
without `-d linux` compiles Dart against `flutter-tester` and does not.

## One file per invocation (hard rule)

Run **each** `integration_test/*_test.dart` in its **own** `flutter test`
invocation. Running several files in one invocation flakes on the second file's
app relaunch ("Unable to start the app on the device"). A CI loop that iterates
the files and aggregates per-file exit codes is the robust gate:

```sh
for f in integration_test/*_test.dart; do
  flutter test "$f" || exit 1
done
```

## Files

- `fake_broker.dart` — reusable in-process broker (register + WS upgrade),
  captures every register body so tests can assert the frozen wire `role`.
- `app_boot_test.dart` — the term registers over real HTTP against the fake
  broker and reaches `connected`; the wire `role` is `worker`/`controller`.
