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

    let channel = FlutterMethodChannel(
      name: "org.example.observerReview.term/window",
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

    NSApp.activate(ignoringOtherApps: true)
    self.makeKeyAndOrderFront(nil)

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
      target = NSRect(x: vis.minX, y: vis.maxY - h, width: w, height: h)
    }

    let pid = Int(getpid())
    let offset = CGFloat((pid % 12) * 24)
    let cascaded = NSRect(x: target.origin.x + offset,
                          y: target.origin.y - offset,  // y goes UP on macOS
                          width: target.size.width,
                          height: target.size.height)
    self.setFrame(cascaded, display: true)
  }
}
