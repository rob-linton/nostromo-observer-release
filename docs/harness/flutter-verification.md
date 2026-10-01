# Flutter end-to-end verification

Archived engineering notes. These excerpts describe behavior and test methods from the original implementation. They are not instructions for the review environment.

~~~~text
## Flutter end-to-end testing
- **Prefer native `integration_test`** (a dev dependency driving the real app: `find` → `tap` →
  `pumpAndSettle` → `expect`; run `flutter test integration_test/<x>_test.dart -d macos`, with
  `takeScreenshot` for a small set of images) over Chrome-MCP (`chrome-devtools`) and over the deprecated
  `flutter_driver`. Chrome-MCP puts the model in the loop on every click, with a `take_snapshot` or
  `take_screenshot` to read after each (millions of tokens and 20–40 minutes for a full battery);
  `integration_test` runs compiled Dart at machine speed with no model tokens and stays as a regression
  test.
- **Layer it:** the backend chain through an API harness; UI behaviour and both halves of governance
  through `integration_test`; then a small, deliberate set of screenshots for visual judgment, which costs
  the same per image either way.
- Use Chrome-MCP only when a web build is the actual demo surface, and then only for a few screenshots.
- Add `Key`s or semantic labels to the widgets under test so the finders are robust.
~~~~
