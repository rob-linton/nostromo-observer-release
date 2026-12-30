# NOSTROMO session dashboard

The Flutter dashboard presents session activity, waiting requests and alerts on macOS. The [desktop entry point](lib/main.dart) shows a disconnected screen by default. To explore synthetic sessions without a desktop connection, run the [standalone Rust example](../examples/observer/README.md).

## Follow an update

- The [API client](lib/src/data/api_client.dart) and [WebSocket client](lib/src/data/ws_client.dart) receive snapshots, events and alerts. The [message model](lib/src/data/models/ws_message.dart) decodes the wire format.
- [State providers](lib/src/state/providers.dart) and the [grid layout](lib/src/state/grid_layout.dart) organise sessions by working directory.
- The [shell](lib/src/ui/shell.dart) renders [session cards](lib/src/ui/session_card.dart). The [alert service](lib/src/ui/alert_service.dart) handles desktop notifications.

## Check the client

From this directory, use the Flutter SDK described in the [verification notes](../docs/verification.md#flutter).

```sh
flutter pub get
flutter analyze --no-pub
flutter test --no-pub
```

The [startup test](test/widget_test.dart) verifies that launching with the default settings leaves live connections off. The other tests cover [message parsing](test/providers_test.dart) and [grid placement](test/grid_layout_test.dart). They do not exercise a native macOS window, real notifications or a running service.
