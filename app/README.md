# Session Observer for macOS

This Flutter desktop client shows a grid of session cards, activity states and alerts. The default build opens **Offline preview** with three synthetic sessions. Window focus, wake and reconnect events leave the preview offline. You can rearrange cards, hide them or return them to the tray. The review app uses a separate macOS bundle identifier and stores window bounds and layout preferences locally.

## Run the preview

Use a Flutter SDK with Dart 3.11.4 or later in the 3.x series, Xcode and the macOS Flutter desktop toolchain. Run these commands from `app/`.

```sh
flutter pub get
flutter test --no-pub
flutter run --no-pub -d macos
```

For an offline dependency cache, use `flutter pub get --offline`. To create a local release build, run `flutter build macos --release --no-pub`. The project uses ad hoc signing for local development. No distribution certificate or team is included.

## Connect to a local review server

Start the review backend with synthetic sessions on a free loopback port. For example, if it listens on port 8787, launch the client with the following build option.

```sh
flutter run --no-pub -d macos --dart-define=OBSERVER_REVIEW_PORT=8787
```

The client uses HTTP and WebSocket on `127.0.0.1` only. A missing or invalid port keeps the preview offline. Use a dedicated backend because the connected client can acknowledge alerts and persist session IDs and project paths in its local preferences. It only displays prompts supplied in snapshots and stream events. It does not poll transcripts or raise other applications’ windows. Rebuild without the port option to return to preview mode.
