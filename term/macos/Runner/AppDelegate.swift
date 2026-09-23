import Cocoa
import FlutterMacOS

@main
class AppDelegate: FlutterAppDelegate {
  override func applicationShouldTerminateAfterLastWindowClosed(_ sender: NSApplication) -> Bool {
    // Closing a term's window quits that term (one window per process). But a
    // B5 hidden worker ORDERS its only window out (setVisible false) and must
    // keep running — and AppKit asks this same question when the last window is
    // merely ordered out, so without this guard every hidden worker quit ~1–3 s
    // after launch (exit 0). Only quit when no window was hidden on purpose.
    return !NSApp.windows.contains { ($0 as? MainFlutterWindow)?.hiddenOnPurpose == true }
  }

  override func applicationSupportsSecureRestorableState(_ app: NSApplication) -> Bool {
    return true
  }
}
