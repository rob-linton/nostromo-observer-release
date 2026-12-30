# NOSTROMO desktop terminal

This Flutter client presents terminal sessions managed by the [Rust broker](../broker/src/). The [entry point](lib/main.dart) starts disconnected by default. For an isolated demonstration of session events, use the [offline observer](../examples/observer/README.md). The example has no terminal control channel.

## Follow a terminal session

- [Broker client](lib/src/broker_client.dart) and [docking API](lib/src/docking_broker.dart) handle communication and pairing.
- [Headless worker](lib/src/headless_worker.dart) and [transcript view](lib/src/ui/transcript_view.dart) track and display worker output.
- [Screen serialisation](lib/src/screen_serializer.dart), [ANSI filtering](lib/src/ansi_sanitize.dart) and [repaint policy](lib/src/repaint_policy.dart) cover terminal rendering and updates.

## Check the client

From this directory, use the Flutter SDK described in the [verification notes](../docs/verification.md#flutter).

```sh
flutter pub get
flutter analyze --no-pub
flutter test --no-pub
```

The [startup test](test/widget_test.dart) checks the disconnected default. The [pairing tests](test/docking_broker_test.dart) use a simulated broker on loopback. These checks do not attach to a terminal or start a real coding agent. Leave live configuration unset and keep the historical integration tools outside this test run. See the [security notes](../SECURITY.md).
