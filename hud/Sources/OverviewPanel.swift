import SwiftUI

/// Owned by the overview, installed in the general panel through its event hook.
@MainActor
final class OverviewInput {
    private let session: OverviewSession
    private let viewport: OverviewViewport
    private var ownsMouse = false
    private var pointer: CGPoint?
    private var scrollTimer: Timer?

    init(session: OverviewSession, viewport: OverviewViewport) {
        self.session = session
        self.viewport = viewport
    }

    func attach(to panel: HUDPanel) {
        panel.intercept = { [weak panel] event in
            guard let panel else { return false }
            return self.handle(event, in: panel)
        }
        panel.onResign = { [weak session] in session?.interrupt() }
        session.onEditing = { [weak panel] editing in
            guard let panel else { return }
            panel.isMovableByWindowBackground = !editing
            panel.becomesKeyOnlyIfNeeded = !editing
            if editing {
                if panel.isVisible { panel.makeKey() }
            } else {
                panel.makeFirstResponder(nil)
                if panel.isKeyWindow { panel.resignKey() }
            }
        }
        session.onEndPress = { [weak self] in self?.stopScrolling() }
    }

    func handle(_ event: NSEvent, in panel: NSPanel) -> Bool {
        let contextClick = event.type == .leftMouseDown && event.modifierFlags.contains(.control)
        guard session.editing || ownsMouse || (contextClick && viewport.toolbarHost != nil) else { return false }
        switch event.type {
        case .keyDown where session.editing && event.keyCode == 53:
            if (panel.firstResponder as? NSTextView)?.hasMarkedText() != true {
                if !event.isARepeat { session.escape() }
                return true
            }
        case .rightMouseDown:
            session.interrupt()
        case .leftMouseDown:
            ownsMouse = false
            session.interrupt()
            if contextClick {
                // Route before SwiftUI starts a button gesture. Native child controls
                // (including the field editor) retain their own context handling.
                guard let toolbar = viewport.toolbarHost, let root = panel.contentView,
                      let parent = root.superview,
                      root.hitTest(parent.convert(event.locationInWindow, from: nil)) === toolbar else { return false }
                toolbar.rightMouseDown(with: event)
                return true
            }
            if session.editing {
                if panel.isVisible && !panel.isKeyWindow { panel.makeKey() }
                if let location = viewport.location(event.locationInWindow), session.press(location) {
                    ownsMouse = true
                    return true
                }
            }
        case .leftMouseDragged where ownsMouse:
            // Keep swallowing the tail of an interrupted gesture even after leaving edit mode.
            if session.pressed {
                pointer = event.locationInWindow
                session.drag(viewport.location(event.locationInWindow))
                if session.dragging && viewport.scrollView != nil && scrollTimer == nil {
                    let timer = Timer(timeInterval: 1.0 / 30, target: self, selector: #selector(scrollTick),
                                      userInfo: nil, repeats: true)
                    scrollTimer = timer
                    RunLoop.main.add(timer, forMode: .common)
                }
            }
            return true
        case .leftMouseUp where ownsMouse:
            ownsMouse = false
            session.release(viewport.location(event.locationInWindow))
            return true
        default: break
        }
        return false
    }

    private func stopScrolling() {
        scrollTimer?.invalidate()
        scrollTimer = nil
        pointer = nil
    }

    @objc private func scrollTick() {
        guard session.dragging, let pointer else { stopScrolling(); return }
        viewport.scrollNearEdge(pointer)
        session.drag(viewport.location(pointer))
    }
}

/// The renderer registers the actual document, never an index into a SwiftUI view tree.
final class OverviewViewport {
    weak var toolbarHost: NSView?
    weak var flat: NSView?
    weak var scroll: NSScrollView?
    var scrollInset = CGPoint.zero
    @MainActor var scrollView: NSScrollView? { scroll?.window != nil ? scroll : nil }
    @MainActor var document: NSView? { scrollView?.documentView ?? flat }
    @MainActor var inset: CGPoint { scrollView != nil ? scrollInset : .zero }

    @MainActor var visible: CGRect {
        guard let document else { return .zero }
        return document.visibleRect.offsetBy(dx: -inset.x, dy: -inset.y)
    }

    @MainActor func location(_ windowPoint: CGPoint) -> CGPoint? {
        guard let document, document.window != nil else { return nil }
        var p = document.convert(windowPoint, from: nil)
        p.x -= inset.x
        p.y -= inset.y
        return visible.contains(p) ? p : nil
    }

    @MainActor func scrollNearEdge(_ pointer: CGPoint) {
        guard let scroll = scrollView, let point = location(pointer) else { return }
        func step(_ offset: CGFloat, _ length: CGFloat) -> CGFloat {
            let edge = min(20, length / 3)
            if offset < edge { return -9 }
            if length - offset < edge { return 9 }
            return 0
        }
        let dx = step(point.x - visible.minX, visible.width)
        let dy = step(point.y - visible.minY, visible.height)
        if dx != 0 || dy != 0 {
            let clip = scroll.contentView
            let bounds = clip.bounds.offsetBy(dx: dx, dy: clip.isFlipped ? dy : -dy)
            clip.scroll(to: clip.constrainBoundsRect(bounds).origin)
            scroll.reflectScrolledClipView(clip)
        }
    }
}

struct OverviewScroll<Content: View>: NSViewRepresentable {
    let viewport: OverviewViewport
    let cursors: [CGRect]
    let size: CGSize
    var inset: CGPoint = .zero
    let content: Content

    final class Canvas: NSHostingView<Content> {
        var cursors: [CGRect] = []
        override func resetCursorRects() {
            super.resetCursorRects()
            for rect in cursors {
                let clipped = rect.intersection(visibleRect)
                if !clipped.isEmpty { addCursorRect(clipped, cursor: .openHand) }
            }
        }

        override func acceptsFirstMouse(for event: NSEvent?) -> Bool { true }
    }

    func makeNSView(context: Context) -> NSScrollView {
        let scroll = NSScrollView()
        scroll.drawsBackground = false
        scroll.borderType = .noBorder
        scroll.scrollerStyle = .overlay
        scroll.autohidesScrollers = true
        scroll.hasVerticalScroller = true
        scroll.hasHorizontalScroller = true
        let canvas = Canvas(rootView: content)
        canvas.isFlipped = true
        canvas.sizingOptions = []
        canvas.frame = CGRect(origin: .zero, size: size)
        scroll.documentView = canvas
        viewport.scroll = scroll
        viewport.scrollInset = inset
        return scroll
    }

    func updateNSView(_ scroll: NSScrollView, context: Context) {
        guard let canvas = scroll.documentView as? Canvas else { return }
        let frames = cursors.map { $0.offsetBy(dx: inset.x, dy: inset.y) }
        if canvas.cursors != frames {
            canvas.cursors = frames
            canvas.window?.invalidateCursorRects(for: canvas)
        }
        canvas.rootView = content
        if canvas.frame.size != size { canvas.setFrameSize(size) }
        viewport.scroll = scroll
        viewport.scrollInset = inset
    }
}
