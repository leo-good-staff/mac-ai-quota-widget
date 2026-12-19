import SwiftUI

/// Keep the short toolbar scrollable without an overlay scroller covering its buttons.
struct OverviewToolbarScroll<Content: View>: NSViewRepresentable {
    let viewport: OverviewViewport
    let size: CGSize
    let content: Content

    func makeNSView(context: Context) -> NSScrollView {
        let scroll = NSScrollView()
        scroll.drawsBackground = false
        scroll.horizontalScrollElasticity = .allowed
        scroll.verticalScrollElasticity = .none
        let toolbar = NSHostingView(rootView: content)
        toolbar.sizingOptions = []
        scroll.documentView = toolbar
        return scroll
    }

    func updateNSView(_ scroll: NSScrollView, context: Context) {
        guard let toolbar = scroll.documentView as? NSHostingView<Content> else { return }
        viewport.toolbarHost = toolbar
        toolbar.rootView = content
        if toolbar.frame.size != size { toolbar.setFrameSize(size) }
    }
}

struct OverviewToolbar: View {
    @ObservedObject var session: OverviewSession
    let token: UUID
    @FocusState private var focused: Bool

    var body: some View {
        HStack(spacing: 7) {
            if let name = session.naming {
                TextField("组名（1–20 字）", text: Binding(
                    get: { session.naming?.id == name.id ? session.naming?.text ?? "" : "" },
                    set: { session.updateName($0, token: name.id) }
                ))
                .focused($focused)
                .onAppear { focused = true }
                .onSubmit { session.submitName(name.id) }
                Button("取消命名") { if name.id == session.naming?.id { session.escape() } }
                Button("确认名称") { session.submitName(name.id) }.buttonStyle(.borderedProminent)
            } else if let prompt = session.confirmation {
                Text(prompt == .reset ? "恢复默认布局？" : "卡片将回到未分组")
                Spacer(minLength: 0)
                Button("取消") { session.perform(token) { session.escape() } }
                Button(prompt == .reset ? "确认恢复" : "删除组", role: .destructive) {
                    session.perform(token) { session.confirm(prompt) }
                }
            } else {
                Picker("列数", selection: Binding(
                    get: { session.layout.preferredColumns },
                    set: { count in session.perform(token) { session.change(.columns(count)) } }
                )) {
                    Text("二列").tag(2)
                    Text("三列").tag(3)
                }
                .labelsHidden()
                .pickerStyle(.segmented)
                .frame(width: 92)
                .help(session.plan.columns != session.layout.preferredColumns
                      ? "当前屏幕宽度不足，暂用二列，宽屏恢复三列" : "选择首页列数")
                Button("新建组") { session.perform(token) { session.startNaming(nil) } }
                Button("撤销") { session.perform(token) { session.undo() } }
                    .disabled(!session.canUndo)
                Spacer(minLength: 0)
                Button("取消") { session.perform(token) { session.cancel() } }
                Button("完成") { session.perform(token) { session.finish() } }
                    .buttonStyle(.borderedProminent)
            }
        }
        .controlSize(.small)
        .font(.system(size: 11))
        .lineLimit(1)
    }
}

struct OverviewHeading: View {
    @ObservedObject var session: OverviewSession
    let heading: OverviewPlan.Heading

    var body: some View {
        HStack(spacing: 4) {
            Text(heading.name).font(.system(size: 11, weight: .semibold)).lineLimit(1)
            Spacer(minLength: 0)
            if let id = heading.id, let token = session.editID {
                Menu {
                    Button("改名") { session.perform(token) { session.startNaming(id) } }
                    Button("删除组…", role: .destructive) { session.perform(token) { session.ask(.delete(id)) } }
                } label: {
                    Image(systemName: "ellipsis.circle").frame(width: 28, height: 20)
                }
                .menuStyle(.borderlessButton)
                .menuIndicator(.hidden)
                .fixedSize()
                .disabled(!session.canDrag)
                .accessibilityLabel("组操作")
            }
        }
        .foregroundStyle(.secondary)
    }
}

struct OverviewContextMenu: View {
    @ObservedObject var session: OverviewSession
    var body: some View {
        if let token = session.editID {
            Button("恢复默认布局…") { session.perform(token) { session.ask(.reset) } }
                .disabled(!session.canDrag)
        } else {
            Button("编辑布局") { session.begin() }
        }
    }
}

/// A native button accepts the first click even when the panel is not key.
struct OverviewButton: NSViewRepresentable {
    let label: String
    var title = ""
    var help: String?
    let action: () -> Void

    final class Button: NSButton {
        var activate: (() -> Void)?
        override func acceptsFirstMouse(for event: NSEvent?) -> Bool { true }
        override var mouseDownCanMoveWindow: Bool { false }

        override func mouseDown(with event: NSEvent) {
            // Route context clicks up the responder chain before NSButton starts tracking.
            if event.modifierFlags.contains(.control) {
                nextResponder?.rightMouseDown(with: event)
            } else {
                super.mouseDown(with: event)
            }
        }

        @objc func invoke() { activate?() }
    }

    func makeNSView(context: Context) -> Button {
        let button = Button()
        button.isBordered = false
        button.font = .systemFont(ofSize: 10, weight: .medium)
        button.contentTintColor = .controlAccentColor
        button.target = button
        button.action = #selector(Button.invoke)
        return button
    }

    func updateNSView(_ button: Button, context: Context) {
        button.setAccessibilityLabel(label)
        button.title = title
        button.toolTip = help
        button.activate = action
    }

    func sizeThatFits(_ proposal: ProposedViewSize, nsView: Button, context: Context) -> CGSize? {
        proposal.replacingUnspecifiedDimensions(by: nsView.intrinsicContentSize)
    }
}

extension OverviewSession {
    var draggableFrames: [CGRect] {
        canDrag ? plan.slots.filter { visible.contains($0.id) }.map(\.frame) : []
    }
}

/// This is a coordinate reference only, never a mouse target.
struct OverviewDocument: NSViewRepresentable {
    let viewport: OverviewViewport
    let cursors: [CGRect]

    final class Reference: NSView {
        var slots: [CGRect] = []
        override var isFlipped: Bool { true }
        override func hitTest(_ point: NSPoint) -> NSView? { nil }
        override func resetCursorRects() {
            for slot in slots {
                let clipped = slot.intersection(visibleRect)
                if !clipped.isEmpty { addCursorRect(clipped, cursor: .openHand) }
            }
        }
    }

    func makeNSView(context: Context) -> Reference { Reference() }

    func updateNSView(_ view: Reference, context: Context) {
        viewport.flat = view
        if view.slots != cursors {
            view.slots = cursors
            view.window?.invalidateCursorRects(for: view)
        }
    }
}
