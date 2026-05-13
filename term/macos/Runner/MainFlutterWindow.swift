import Cocoa
import FlutterMacOS

class MainFlutterWindow: NSWindow {
  override func awakeFromNib() {
    let flutterViewController = FlutterViewController()
    let windowFrame = self.frame
    self.contentViewController = flutterViewController
    self.setFrame(windowFrame, display: true)

    RegisterGeneratedPlugins(registry: flutterViewController)

    // Method channel so Dart can update the macOS window title.
    let channel = FlutterMethodChannel(
      name: "net.ExampleCompany.term/window",
      binaryMessenger: flutterViewController.engine.binaryMessenger
    )
    channel.setMethodCallHandler { [weak self] (call, result) in
      guard let self = self else { result(nil); return }
      switch call.method {
      case "setTitle":
        if let t = call.arguments as? String {
          self.title = t
          result(nil)
        } else {
          result(FlutterError(code: "bad_args", message: "expected String", details: nil))
        }
      case "setDockIcon":
        // Argument: "controller" | "worker" | nil.
        // Swaps NSApp.applicationIconImage to a subtly different variant
        // so the dock distinguishes a controller window from worker
        // windows. Same-bundle multi-process behavior on macOS will
        // coalesce icons; this is best-effort.
        let variant = call.arguments as? String ?? "worker"
        let name = variant == "controller" ? "ControllerIcon" : "WorkerIcon"
        if let img = NSImage(named: name) {
          NSApp.applicationIconImage = img
          result(nil)
        } else {
          result(FlutterError(code: "missing_asset",
                              message: "image \(name) not found in bundle",
                              details: nil))
        }
      default:
        result(FlutterMethodNotImplemented)
      }
    }

    super.awakeFromNib()

    // Each additional `term` process launched while another is running tends
    // to put its window behind the existing one (NSWindow restoration sees
    // the same saved frame). Two fixes:
    //   1. Force activate so the new window comes to the front on launch.
    //   2. Cascade the frame by an offset based on PID so multiple windows
    //      don't sit at exactly the same coords.
    NSApp.activate(ignoringOtherApps: true)
    self.makeKeyAndOrderFront(nil)

    // PID-based cascade: each new process offsets its window by N×24 px
    // (down + right) from the saved frame. Keeps windows visually distinct
    // when you spawn 5 workers in a row.
    let pid = Int(getpid())
    let offset = CGFloat((pid % 12) * 24)
    let f = self.frame
    let cascaded = NSRect(x: f.origin.x + offset,
                          y: f.origin.y - offset,  // y goes UP on macOS
                          width: f.size.width,
                          height: f.size.height)
    self.setFrame(cascaded, display: true)
  }
}
