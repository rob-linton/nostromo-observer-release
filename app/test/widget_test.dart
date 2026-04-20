// The full `ObserverApp` widget is tested manually via `flutter run -d macos`
// — it mounts a `MacosWindow` + `window_manager` which require a real NSWindow
// and fail inside `flutter_test`'s fake-async harness (pending visual-effect
// timers).
//
// Unit-testable data-layer behaviour lives in `providers_test.dart`.

void main() {}
