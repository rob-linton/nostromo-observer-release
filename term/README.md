# Desktop terminal

The Flutter client runs on macOS and Linux. Its default **Preview console** opens a terminal and roster with synthetic activity. It does not read broker credentials, connect to a service or start an agent. The preview is static. You can explore the sidebar, shortcuts and themes.

## Run the preview

Use a Flutter SDK with Dart 3.11.4 or later in the 3.x series and the desktop toolchain for your OS. On macOS this requires Xcode. On Linux use a graphical desktop with the Flutter Linux build dependencies and GTK development headers. Run these commands from `term/`.

```sh
flutter pub get
flutter test --no-pub
flutter run --no-pub -d macos
```

Use `-d linux` on Linux. When package versions are already cached you can use `flutter pub get --offline`. For a local release build run `flutter build macos --release --no-pub` or `flutter build linux --release --no-pub`. The macOS target uses ad hoc signing and runs outside the App Sandbox to support optional child processes.

Use **⌘/** on macOS or **Ctrl+Shift+/** on Linux for help. Cycle themes with **⌘Y** or **Ctrl+Shift+Y**. Theme preferences and the recent directory list use `~/.observer-term-review/`. The bundled Antonio font is covered by [its license](assets/fonts/Antonio-OFL.txt).

## Connect to an isolated review broker

Use a dedicated OS account and an empty test directory. Start a local review broker that writes its bearer token to `~/.observer-term-review/token`. Match the port to that broker, for example 8910.

```sh
flutter run --no-pub -d macos --dart-define=OBSERVER_REVIEW_BROKER_PORT=8910
```

This connects only to `127.0.0.1`. An absent or invalid port selects the offline preview. **Open console** asks for a directory to register. The broker can receive directory paths, display geometry and slot changes. With this option alone the terminal cannot launch agents. Layouts, slots and pairing require matching broker endpoints. Pairing also requires the broker’s separate `mint.token` for privileged actions. Account-management requests and private automation hooks have been removed.

## Optional live sessions

A build with both the broker port and `--dart-define=OBSERVER_REVIEW_AGENTS=true` enables live launches. **Start live XO** then starts the locally installed `claude` CLI in a directory you choose. This option is unnecessary for review. A live broker can request additional worker processes and send input. Terminal output and worker transcripts are sent to the broker. The CLI may use a network service, consume billable resources or modify files. Use a trusted review broker and an isolated test account with no production credentials.

The client sets `CLAUDE_CONFIG_DIR` to `~/.observer-term-review/agent-config` and leaves normal CLI permission checks in place. This does not isolate the filesystem, system keychain or project-level settings. The live CLI must be installed separately and available on `PATH`. Worker process management uses `setsid` on Linux or the system Perl interpreter on macOS. Rebuild without either option to return to the offline preview.
