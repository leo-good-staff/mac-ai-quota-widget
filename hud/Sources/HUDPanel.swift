import AppKit
import SwiftUI
import WebKit

final class HUDPanel: NSPanel {
    var intercept: ((NSEvent) -> Bool)?
    var onResign: (() -> Void)?

    weak var capsuleHover: CapsuleHoverView?

    override func orderOut(_ sender: Any?) {
        capsuleHover?.dismiss()
        super.orderOut(sender)
    }

    override func sendEvent(_ event: NSEvent) {
        if let capsuleHover {
            switch event.type {
            case .mouseMoved:
                capsuleHover.mouseMoved(with: event)
            case .leftMouseDown, .rightMouseDown, .otherMouseDown, .leftMouseDragged:
                capsuleHover.dismiss()
            default: break
            }
        }
        if intercept?(event) != true { super.sendEvent(event) }
    }

    override func resignKey() {
        onResign?()
        super.resignKey()
    }

    override var canBecomeKey: Bool { true }

    // A nonactivating panel can have a field editor or WKWebView while another app owns the menu bar.
    override func performKeyEquivalent(with event: NSEvent) -> Bool {
        if event.modifierFlags.contains(.command),
           isTextInputResponder(firstResponder),
           NSApp.mainMenu?.performKeyEquivalent(with: event) == true {
            return true
        }
        return super.performKeyEquivalent(with: event)
    }

    private func isTextInputResponder(_ responder: NSResponder?) -> Bool {
        if responder is NSTextView { return true }
        guard let view = responder as? NSView else { return false }
        return sequence(first: view, next: \.superview).contains { $0 is WKWebView }
    }
}

/// NSHostingView that turns every non-interactive area into a drag handle.
/// Buttons handle their own mouseDown deeper in the view tree, so only
/// background / label regions ever reach this override.
final class DraggableHostingView<Content: View>: NSHostingView<Content> {
    override func acceptsFirstMouse(for event: NSEvent?) -> Bool { true }

    override func mouseDown(with event: NSEvent) {
        guard let window, window.isMovableByWindowBackground, !event.modifierFlags.contains(.control) else {
            super.mouseDown(with: event)
            return
        }
        window.performDrag(with: event)
    }
}

/// V2 is a bottom-left origin. Only a matching height can recover the top edge.
struct HUDWindowPosition {
    var top: CGPoint?
    private(set) var legacy: CGPoint?

    init(defaults: UserDefaults? = nil) {
        guard let defaults,
              let x = defaults.object(forKey: "aiqh.hudOriginV2.x") as? Double, x.isFinite,
              let y = defaults.object(forKey: "aiqh.hudOriginV2.y") as? Double, y.isFinite else { return }
        if let v3 = defaults.object(forKey: "aiqh.hudAnchorV3") as? [String: Double],
           v3["x"] == x, v3["y"] == y, let h = v3["height"], h > 0, (y + h).isFinite {
            top = CGPoint(x: x, y: y + h)
        } else {
            legacy = CGPoint(x: x, y: y)
        }
    }

    func persist(_ frame: CGRect, defaults: UserDefaults) {
        defaults.set(Double(frame.minX), forKey: "aiqh.hudOriginV2.x")
        defaults.set(Double(frame.minY), forKey: "aiqh.hudOriginV2.y")
        defaults.set(["x": Double(frame.minX), "y": Double(frame.minY), "height": Double(frame.height)],
                     forKey: "aiqh.hudAnchorV3")
    }

    func frame(size: CGSize, safe: CGRect) -> CGRect {
        let x = top?.x ?? legacy?.x ?? safe.minX + 8
        let y = top?.y ?? legacy.map { $0.y + size.height } ?? safe.maxY - 196
        let anchor = CGRect(x: x, y: y, width: 0, height: 0)
        if size.width >= 120 && size.height >= 120 {
            return HUDWindowLayout.resizedFrame(currentFrame: anchor, targetSize: size, visibleFrame: safe)
        }
        // Capsules and extremely small screens must bypass the web tool's 120pt minimum.
        let dx = min(8, max(0, (safe.width - size.width) / 2))
        let dy = min(4, max(0, (safe.height - size.height) / 2))
        let left = max(safe.minX + dx, min(x, safe.maxX - size.width - dx))
        let bottom = max(safe.minY + dy, min(y - size.height, safe.maxY - dy - size.height))
        return CGRect(x: left.rounded(), y: bottom.rounded(), width: size.width, height: size.height)
    }
}
