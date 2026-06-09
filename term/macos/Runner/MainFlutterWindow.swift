import Cocoa
import CoreGraphics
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

    // Size + place the window relative to the largest EXTERNAL monitor (if one
    // is connected):
    //   width  = 1/3 of that monitor's width
    //   height = 1/2 of that monitor's height
    // anchored at its top-left, then PID-cascaded so stacked windows stay
    // visually distinct. With NO external monitor, keep the default frame
    // (laptop-only sessions get the default width/height). A display is
    // "external" when it is not the built-in panel (CGDisplayIsBuiltin ==
    // false); on a desktop Mac with no built-in, the largest attached display
    // is used. Applies to every term window — worker and controller alike.
    func isBuiltin(_ screen: NSScreen) -> Bool {
      guard let num = screen.deviceDescription[
        NSDeviceDescriptionKey("NSScreenNumber")] as? NSNumber else { return false }
      return CGDisplayIsBuiltin(CGDirectDisplayID(num.uint32Value)) != 0
    }
    let externals = NSScreen.screens.filter { !isBuiltin($0) }
    let largestExternal = externals.max {
      ($0.frame.width * $0.frame.height) < ($1.frame.width * $1.frame.height)
    }

    var target = self.frame  // default (xib) frame when no external monitor
    if let ext = largestExternal {
      let w = (ext.frame.width / 3.0).rounded(.down)
      let h = (ext.frame.height / 2.0).rounded(.down)
      let vis = ext.visibleFrame  // excludes the menu bar / Dock
      // Top-left of the external monitor's usable area (y is bottom-origin).
      target = NSRect(x: vis.minX, y: vis.maxY - h, width: w, height: h)
    }

    // PID-based cascade: each new process offsets its window by N×24 px
    // (down + right) so multiple windows don't sit at identical coords.
    let pid = Int(getpid())
    let offset = CGFloat((pid % 12) * 24)
    let cascaded = NSRect(x: target.origin.x + offset,
                          y: target.origin.y - offset,  // y goes UP on macOS
                          width: target.size.width,
                          height: target.size.height)
    self.setFrame(cascaded, display: true)
  }
}
