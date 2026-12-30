import Cocoa
import CoreGraphics
import FlutterMacOS

class MainFlutterWindow: NSWindow {
  /// True while this window is ordered out by a B5 `setVisible(false)` — the
  /// AppDelegate must not treat that as "last window closed" and quit.
  var hiddenOnPurpose = false

  override func awakeFromNib() {
    let flutterViewController = FlutterViewController()
    let windowFrame = self.frame
    self.contentViewController = flutterViewController
    self.setFrame(windowFrame, display: true)

    RegisterGeneratedPlugins(registry: flutterViewController)

    // Method channel so Dart can update the macOS window title.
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
      case "setVisible":
        // B5: hide/show this window without killing the process. A hidden
        // worker keeps its pty + broker WS alive (still on the bus, still
        // nudgeable) — hide is window-only. orderOut removes it from screen +
        // the window list; makeKeyAndOrderFront brings it back.
        let visible = call.arguments as? Bool ?? true
        if visible {
          self.hiddenOnPurpose = false
          NSApp.activate(ignoringOtherApps: true)
          self.makeKeyAndOrderFront(nil)
        } else {
          self.hiddenOnPurpose = true
          self.orderOut(nil)
        }
        result(nil)
      case "getGeometry":
        // Report the current window frame + the display it's on + all
        // connected displays, all in TOP-LEFT global coordinates (the wire
        // format the broker's layout store uses). Used by "save layout".
        result(self.geometryDict())
      case "applyGeometry":
        // Move/resize the window to a saved frame, resolving the saved display
        // fingerprint against currently-connected displays (falling back to the
        // absolute frame, clamped on-screen, if that display is gone). Used by
        // "apply layout".
        if let args = call.arguments as? [String: Any] {
          self.applyGeometry(args)
          result(nil)
        } else {
          result(FlutterError(code: "bad_args", message: "expected map", details: nil))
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

  // MARK: - Window-layout geometry (org.example.observerReview.term/window)
  //
  // macOS is bottom-origin: the global coordinate space has (0,0) at the
  // bottom-left of the PRIMARY screen (NSScreen.screens.first), y increasing
  // up. The layout store on the broker uses TOP-LEFT global coordinates so the
  // Dart/Rust sides never juggle origins. These helpers do the flip here.

  private func primaryHeight() -> CGFloat {
    return NSScreen.screens.first?.frame.height ?? 0
  }

  /// Bottom-origin NSRect → top-left global origin (x, y).
  private func topLeft(of rect: NSRect) -> (x: Int, y: Int) {
    let ph = primaryHeight()
    return (Int(rect.origin.x), Int(ph - (rect.origin.y + rect.height)))
  }

  /// Top-left global frame → bottom-origin NSRect.
  private func cocoaRect(topLeftX x: CGFloat, y: CGFloat, w: CGFloat, h: CGFloat) -> NSRect {
    let ph = primaryHeight()
    return NSRect(x: x, y: ph - y - h, width: w, height: h)
  }

  private func intOf(_ v: Any?) -> Int {
    if let n = v as? NSNumber { return n.intValue }
    if let i = v as? Int { return i }
    return 0
  }

  /// A stable-ish fingerprint of one display (top-left origin space).
  private func fingerprint(_ screen: NSScreen) -> [String: Any] {
    var idStr = ""
    if let num = screen.deviceDescription[NSDeviceDescriptionKey("NSScreenNumber")] as? NSNumber {
      let did = CGDirectDisplayID(num.uint32Value)
      if let uuidRef = CGDisplayCreateUUIDFromDisplayID(did)?.takeRetainedValue() {
        idStr = (CFUUIDCreateString(nil, uuidRef) as String?) ?? ""
      }
    }
    var nameStr = "display"
    if #available(macOS 10.15, *) { nameStr = screen.localizedName }
    let tl = topLeft(of: screen.frame)
    return [
      "id": idStr,
      "name": nameStr,
      "width": Int(screen.frame.width),
      "height": Int(screen.frame.height),
      "originX": tl.x,
      "originY": tl.y,
    ]
  }

  /// Current geometry for "save layout".
  private func geometryDict() -> [String: Any] {
    let f = self.frame
    let tl = topLeft(of: f)
    let scr = self.screen ?? NSScreen.main ?? NSScreen.screens.first
    var dict: [String: Any] = [
      "w": Int(f.width),
      "h": Int(f.height),
      "absX": tl.x,
      "absY": tl.y,
      "displays": NSScreen.screens.map { fingerprint($0) },
    ]
    if let s = scr {
      let disp = fingerprint(s)
      dict["display"] = disp
      dict["xRel"] = tl.x - (disp["originX"] as? Int ?? 0)
      dict["yRel"] = tl.y - (disp["originY"] as? Int ?? 0)
    } else {
      dict["display"] = ["id": "", "name": "display", "width": 0, "height": 0,
                         "originX": 0, "originY": 0]
      dict["xRel"] = tl.x
      dict["yRel"] = tl.y
    }
    return dict
  }

  /// Move/resize the window for "apply layout".
  private func applyGeometry(_ args: [String: Any]) {
    let xRel = intOf(args["xRel"])
    let yRel = intOf(args["yRel"])
    let w = intOf(args["w"])
    let h = intOf(args["h"])
    let absX = intOf(args["absX"])
    let absY = intOf(args["absY"])
    let dId = args["displayId"] as? String ?? ""
    let dName = args["displayName"] as? String ?? ""
    let dW = intOf(args["displayWidth"])
    let dH = intOf(args["displayHeight"])

    // Resolve the target display: by stable id first, then by name+dimensions
    // (a re-plugged monitor can get a fresh UUID but keep its name/size).
    var chosen: NSScreen? = nil
    if !dId.isEmpty {
      chosen = NSScreen.screens.first { (fingerprint($0)["id"] as? String) == dId }
    }
    if chosen == nil && !dName.isEmpty {
      chosen = NSScreen.screens.first { s in
        let fp = fingerprint(s)
        return (fp["name"] as? String) == dName
          && (fp["width"] as? Int) == dW
          && (fp["height"] as? Int) == dH
      }
    }

    var topX: CGFloat
    var topY: CGFloat
    if let s = chosen {
      let fp = fingerprint(s)
      topX = CGFloat((fp["originX"] as? Int ?? 0) + xRel)
      topY = CGFloat((fp["originY"] as? Int ?? 0) + yRel)
    } else {
      // Display absent → fall back to the absolute frame saved at capture time.
      topX = CGFloat(absX)
      topY = CGFloat(absY)
    }

    var rect = cocoaRect(topLeftX: topX, y: topY, w: CGFloat(w), h: CGFloat(h))
    rect = clampToScreens(rect)
    self.setFrame(rect, display: true)
  }

  /// Keep the window visible: if `rect` doesn't intersect any screen (e.g. a
  /// saved monitor is gone), re-anchor it to the top-left of the main screen's
  /// usable area with the saved size clamped to that screen.
  private func clampToScreens(_ rect: NSRect) -> NSRect {
    if NSScreen.screens.contains(where: { $0.frame.intersects(rect) }) {
      return rect
    }
    guard let main = NSScreen.main ?? NSScreen.screens.first else { return rect }
    let vis = main.visibleFrame
    let w = min(rect.width, vis.width)
    let h = min(rect.height, vis.height)
    return NSRect(x: vis.minX, y: vis.maxY - h, width: w, height: h)
  }
}
