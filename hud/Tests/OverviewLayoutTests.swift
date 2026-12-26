import AppKit
import SwiftUI

private final class FixtureBridge: URLProtocol {
    private static let lock = NSLock()
    private static var paths: [String] = []
    static var requests: [String] { lock.withLock { paths } }
    override class func canInit(with request: URLRequest) -> Bool { true }
    override class func canonicalRequest(for request: URLRequest) -> URLRequest { request }
    override func startLoading() {
        let path = request.url!.path
        Self.lock.withLock { Self.paths.append(path) }
        let code = ["/health", "/v1/snapshot"].contains(path) ? 200 : 404
        let reply = HTTPURLResponse(url: request.url!, statusCode: code, httpVersion: nil, headerFields: nil)!
        client?.urlProtocol(self, didReceive: reply, cacheStoragePolicy: .notAllowed)
        client?.urlProtocol(self, didLoad: Data(#"{"watchdog":{"state":"healthy"},"rotation":{"preview":[{"model":"gemini-helium-xhigh","quota_pct":6.2}]}}"#.utf8))
        client?.urlProtocolDidFinishLoading(self)
    }
    override func stopLoading() {}
}

private final class LayoutDefaults: UserDefaults {
    var raw: Data?
    var writes = 0
    var fail = false
    var values: [String: Any] = [:]
    override func object(forKey key: String) -> Any? {
        if key == OverviewStore.key { return raw }
        return values[key]
    }
    override func set(_ value: Any?, forKey key: String) {
        if key == OverviewStore.key {
            writes += 1
            if !fail { raw = value as? Data }
        } else { values[key] = value }
    }
    override func bool(forKey key: String) -> Bool { object(forKey: key) as? Bool ?? false }
}

@main @MainActor
struct OverviewLayoutTests {
    static var checks = 0
    static var failures = 0
    static func check(_ ok: Bool, _ message: String) {
        checks += 1
        if !ok { print("FAIL: \(message)"); failures += 1 }
    }

    static func fixture(_ directory: URL, multipleAccounts: Bool = false) async throws -> DataLoader {
        let url = directory.appendingPathComponent("quota.json")
        let ids = ["codex", "agy-gemini", "agy-claude", "kimi", "alibabatokenplan", "minimax", "workbuddy"]
        let names = ["Codex", "Gemini", "Claude", "Kimi", "百炼", "MiniMax", "WorkBuddy"]
        let values = [[63.0], [15, 95], [4.5, 100], [23, 14, 94], [0], [3, 100], [0]]
        let rows: [[String: Any]] = ids.indices.map { i in
            let periods = [4, 6].contains(i) ? ["月"] : (i == 3 ? ["月", "周", "5h"] : ["周", "5h"])
            let gauges: [[String: Any]] = zip(periods, values[i]).map { period, pct in
                let date = Date().addingTimeInterval(period == "5h" ? 3600 : 432000)
                return ["period": period, "remaining_pct": pct, "resets_at": ISO8601DateFormatter().string(from: date)]
            }
            var row: [String: Any] = ["id": ids[i], "name": names[i], "gauges": gauges, "detected": true]
            if multipleAccounts && i < 3 {
                row["account_key"] = "acc_a"
                row["accounts"] = [
                    ["account_key": "acc_a", "alias": "usr100429912345", "gauges": gauges],
                    ["account_key": "acc_old", "state": "account_missing"],
                    ["account_key": "acc_b", "alias": "团队", "gauges": [["period": "周", "remaining_pct": 41]]],
                    ["account_key": "acc_c", "alias": "工作室", "gauges": [["period": "周", "remaining_pct": 23]]]
                ] as [[String: Any]]
            }
            if i == 4 || i == 6 { row["credits"] = ["remaining": 0, "total": i == 4 ? 171200 : 52800] }
            if i == 6 { row["status"] = "auth_required" }
            return row
        }
        try JSONSerialization.data(withJSONObject: ["schema_version": 2, "channels": rows,
            "auto_refresh": ["enabled": false]]).write(to: url)
        let config = URLSessionConfiguration.ephemeral
        config.protocolClasses = [FixtureBridge.self]
        let loader = DataLoader(quotaURL: url, manualSnapshotURL: directory.appendingPathComponent("manual.json"),
                                aoURL: URL(string: "http://fixture.invalid/v1/snapshot")!,
                                pacingConfigURL: directory.appendingPathComponent("pacing.json"),
                                injectedSession: URLSession(configuration: config))
        loader.refresh()
        for _ in 0..<150 {
            try await Task.sleep(for: .milliseconds(20))
            if loader.widget?.channels.count == 7 && loader.ao != nil && FixtureBridge.requests.count >= 3 { break }
        }
        check(loader.widget?.channels.count == 7 && loader.aoAvailable, "seven channels plus AO")
        return loader
    }

    // Measure the real SwiftUI text frames, independently of the card layout constants.
    static func cardAlignmentTests(loader: DataLoader) async throws {
        func gauge(_ period: String, _ value: Double?, _ reset: String?, _ style: ResetStyle = .normal) -> GaugeDatum {
            GaugeDatum(period: period, remaining: value, resetText: reset, resetStyle: style)
        }
        func card(_ name: String, _ gauges: [GaugeDatum], _ credits: String? = nil) -> ChannelQuota {
            ChannelQuota(id: name, name: name, gauges: gauges, subText: credits, detailTooltip: nil, isStale: false)
        }
        let rows = [
            card("Codex", [gauge("周", 30, "12-25")]),
            card("Claude", [gauge("周", 100, "—", .muted), gauge("5h", 100, "满额", .muted)]),
            card("Gemini", [gauge("周", 6.2, "12-20"), gauge("5h", 91, "20:03", .hourly)]),
            card("Kimi", [gauge("月", 23, "12-28"), gauge("周", 0, "12-24"), gauge("5h", 100, "17:44", .hourly)]),
            card("WorkBuddy", [gauge("月", 0.2, "12-24")], "100/52.9k分"),
            card("MiniMax", [gauge("周", 0, "12-24"), gauge("5h", 100, "21:40", .hourly)]),
            card("百炼", [gauge("月", 0, "12-29")], "0/171.2k分")
        ]
        let groups = ["御三家", "国模要争气"].map { OverviewLayout.Group(id: UUID(), name: $0) }
        var edges = rows
        edges[3] = card("Kimi", [gauge("月", 9.99, "12-28"), gauge("周", nil, "—"), gauge("5h", 100, "17:44")])
        edges[4] = card("WorkBuddy", [gauge("月", nil, nil)], "100/52.9k分")
        edges[4].alert = ChannelAlert(badge: "需重登", detail: "请重新连接", isError: true)
        let offline = DataLoader() // never started
        let session = OverviewSession(defaults: LayoutDefaults())
        for columns in [2, 3] {
            var layout = OverviewLayout(preferredColumns: columns, groups: groups)
            for (i, row) in rows.enumerated() { layout.membership[.channel(row.id)] = groups[i < 3 ? 0 : 1].id }
            let plan = layout.measure(sections: layout.project(rows.map { .channel($0.id) } + [.ao]), empty: false, editing: false,
                                      safe: CGRect(x: 0, y: 0, width: 900, height: 900))
            let size = CGSize(width: plan.contentWidth, height: plan.contentHeight)
            for (dark, edge) in [(false, false), (true, false), (false, true), (true, true)] {
                let cards = Dictionary(uniqueKeysWithValues: (edge ? edges : rows).map { ($0.id, $0) })
                let tag = "\(columns)-\(dark ? "dark" : "light")" + (edge ? "-edge" : "")
                let view = ZStack(alignment: .topLeading) {
                    ForEach(plan.headings) { heading in
                        OverviewHeading(session: session, heading: heading)
                            .frame(width: heading.frame.width, height: heading.frame.height)
                            .position(x: heading.frame.midX, y: heading.frame.midY)
                    }
                    ForEach(plan.slots) { slot in
                        Group {
                            if case .channel(let id) = slot.id, let channel = cards[id] {
                                ProviderCard(channel: channel, isRefreshing: edge && id == "Codex", alert: channel.alert)
                            } else {
                                AOCard(loader: edge ? offline : loader)
                            }
                        }
                        .frame(width: slot.frame.width, height: slot.frame.height)
                        .position(x: slot.frame.midX, y: slot.frame.midY)
                    }
                }
                .frame(width: size.width, height: size.height)
                .padding(12)
                .background(dark ? Color(white: 0.12) : Color(white: 0.98))
                .environment(\.colorScheme, dark ? .dark : .light)
                .environment(\.accessibilityEnabled, true)
                let panel = NSPanel(contentRect: CGRect(origin: .zero, size: size), styleMask: [.borderless, .nonactivatingPanel],
                                    backing: .buffered, defer: false)
                panel.appearance = NSAppearance(named: dark ? .darkAqua : .aqua)
                let host = NSHostingView(rootView: view)
                panel.contentView = host
                defer { panel.contentView = nil }
                panel.setContentSize(host.fittingSize)
                try await Task.sleep(for: .milliseconds(50))
                host.layoutSubtreeIfNeeded()
                if let path = ProcessInfo.processInfo.environment["HUD_CARD_PREVIEW"],
                   let image = host.bitmapImageRepForCachingDisplay(in: host.bounds) {
                    host.cacheDisplay(in: host.bounds, to: image)
                    try image.representation(using: .png, properties: [:])!.write(to: URL(fileURLWithPath: path + "/" + tag + ".png"))
                }
                let texts = (host.accessibilityChildren() ?? []).compactMap { child -> (String, CGRect)? in
                    let node = child as AnyObject
                    guard let label = node.accessibilityValue?() as String?, let frame = node.accessibilityFrame?() else { return nil }
                    let rect = panel.convertFromScreen(frame)
                    return (label, CGRect(x: rect.minX - 12, y: host.bounds.height - rect.maxY - 12,
                                          width: rect.width, height: rect.height))
                }
                var lines = [[CGRect]](repeating: [], count: 5)
                check(plan.columns == columns && plan.slots.count == 8 && !panel.isVisible, "\(tag) isolated grid")
                if edge {
                    check(texts.contains { $0.0 == "需重登" } && texts.contains { $0.0 == "离线" }
                          && texts.contains { $0.0 == "10.0%" }, "\(tag) badge, offline and rounded decimal")
                }
                for slot in plan.slots {
                    let content = texts.filter { slot.frame.contains(CGPoint(x: $0.1.midX, y: $0.1.midY)) }
                    var centers: [CGFloat] = []
                    for (value, rect) in content {
                        let box = rect.offsetBy(dx: -slot.frame.minX, dy: -slot.frame.minY)
                        if cards[value] != nil || value == "AO 路由" { lines[0].append(box) }
                        else if value.hasSuffix("%") || (value == "--" && box.midY > 24) {
                            lines[1].append(box)
                            centers.append(box.midX)
                            check(box.width < 40, "\(tag) \(value) fits inside ring")
                        }
                        else if ["周", "月", "5h", "AO"].contains(value) { lines[2].append(box) }
                        else if value.hasPrefix("12-") || value.contains(":") || ["—", "满额", "离线"].contains(value) { lines[3].append(box) }
                        else if value.hasSuffix("分") { lines[4].append(box) }
                    }
                    let span = (centers.min() ?? 0) + (centers.max() ?? 0)
                    check(abs(span - slot.frame.width) <= 1, "\(tag) centered \(slot.id)")
                }
                for (i, line) in lines.enumerated() {
                    let ys = line.map(\.midY)
                    check(line.count == [8, 13, 13, 12, 2][i], "\(tag) row \(i) count \(line.count)")
                    let delta = (ys.max() ?? 99) - (ys.min() ?? 0)
                    let heights = Set(line.map(\.height))
                    check(delta <= 0.5 && heights.count == 1, "\(tag) row \(i) Δy=\(delta) heights=\(heights)")
                    if ProcessInfo.processInfo.environment["HUD_CARD_PREVIEW"] != nil {
                        print(tag, "row", i, "y", ys, "height", heights)
                    }
                }
            }
        }
    }

    static func descendants(_ view: NSView) -> [NSView] {
        [view] + view.subviews.flatMap(descendants)
    }

    static func switcherTests(in directory: URL) async throws {
        try FileManager.default.createDirectory(at: directory, withIntermediateDirectories: true)
        let loader = try await fixture(directory, multipleAccounts: true)
        defer { loader.stop() }
        let state = HUDState(defaults: LayoutDefaults())
        state.observeOverview(loader)
        let session = state.overview
        let panel = HUDPanel(contentRect: .zero, styleMask: [.borderless, .nonactivatingPanel],
                             backing: .buffered, defer: false)
        panel.isMovableByWindowBackground = true
        panel.becomesKeyOnlyIfNeeded = true
        OverviewInput(session: session, viewport: state.viewport).attach(to: panel)
        let host = DraggableHostingView(rootView: ExpandedCard(loader: loader, state: state)
            .environment(\.channelIcons, ChannelIconStore(directory: directory.appendingPathComponent("icons")))
            .environment(\.accessibilityEnabled, true).fixedSize())
        panel.contentView = host
        panel.alphaValue = 0
        panel.ignoresMouseEvents = true
        panel.setFrameOrigin(CGPoint(x: -50000, y: -50000))
        panel.order(.below, relativeTo: 0)
        defer { panel.orderOut(nil); panel.contentView = nil }
        func settle() async throws {
            try await Task.sleep(for: .milliseconds(80))
            panel.setContentSize(host.fittingSize)
            host.layoutSubtreeIfNeeded()
        }
        func arrows(_ title: String) -> [OverviewButton.Button] {
            descendants(host).compactMap { $0 as? OverviewButton.Button }.filter { $0.title == title }
                .sorted { $0.convert($0.bounds, to: nil).midX < $1.convert($1.bounds, to: nil).midX }
        }
        for columns in [2, 3] {
            session.setSafe(CGRect(x: 0, y: 0, width: columns == 2 ? 400 : 900, height: 900))
            try await settle()
            let texts = (host.accessibilityChildren() ?? []).compactMap { item -> (String, CGRect)? in
                let node = item as AnyObject
                guard let text = node.accessibilityValue?() as String?, let frame = node.accessibilityFrame?() else { return nil }
                let rect = panel.convertFromScreen(frame)
                return (text, CGRect(x: rect.minX, y: host.bounds.height - rect.maxY, width: rect.width, height: rect.height))
            }
            let plan = session.plan
            let slot = plan.slots.first { $0.pairedID != nil }!
            let box = slot.frame.offsetBy(dx: plan.bodyOrigin.x, dy: plan.bodyOrigin.y)
            for (side, labels) in [["Gemini", "15%", "95%"], ["Claude", "4.5%", "100%"]].enumerated() {
                let half = CGRect(x: box.minX + CGFloat(side) * 166, y: box.minY, width: 166, height: 94)
                let inside = texts.filter { half.contains($0.1) }.map(\.0)
                check(labels.allSatisfy(inside.contains) && inside.contains("周") && inside.contains("5h"),
                      "\(columns) columns: \(labels) in bounds \(inside)")
            }
            check(texts.contains { $0.0 == "Codex · usr10042..." } &&
                  texts.contains { $0.0 == "Antigravity · usr100429912..." }, "compact titles")
            check(!texts.contains { $0.0.contains("acc_") }, "no internal key in titles")
            check(arrows("‹").count == 2 && arrows("›").count == 2, "one switcher per multi-account card")
            if let path = ProcessInfo.processInfo.environment["HUD_TEST_PREVIEW"],
               let image = host.bitmapImageRepForCachingDisplay(in: host.bounds) {
                host.cacheDisplay(in: host.bounds, to: image)
                try image.representation(using: .png, properties: [:])!.write(to: URL(fileURLWithPath: path + ".merged-\(columns).png"))
            }
        }
        func click(_ title: String, at index: Int, expected: [String]) async throws {
            let buttons = arrows(title)
            guard buttons.indices.contains(index), let parent = host.superview else {
                check(false, "missing arrow \(title)")
                return
            }
            let button = buttons[index]
            let point = button.convert(CGPoint(x: button.bounds.midX, y: button.bounds.midY), to: nil)
            let frame = panel.frame
            guard host.hitTest(parent.convert(point, from: nil)) === button else {
                check(false, "arrow hit by another view")
                return
            }
            func event(_ type: NSEvent.EventType) -> NSEvent {
                NSEvent.mouseEvent(with: type, location: point, modifierFlags: [], timestamp: ProcessInfo.processInfo.systemUptime,
                                   windowNumber: panel.windowNumber, context: nil, eventNumber: 1,
                                   clickCount: 1, pressure: type == .leftMouseDown ? 1 : 0)!
            }
            let down = event(.leftMouseDown)
            check(!panel.isKeyWindow && !NSApp.isActive && button.acceptsFirstMouse(for: down) &&
                  !button.mouseDownCanMoveWindow, "inactive click does not start a drag")
            NSApp.postEvent(event(.leftMouseUp), atStart: true)
            panel.sendEvent(down)
            _ = NSApp.nextEvent(matching: .leftMouseUp, until: .distantPast, inMode: .default, dequeue: true)
            for _ in 0..<100 where loader.widget?.channels.prefix(3).compactMap(\.selectedKey) != expected {
                try await Task.sleep(for: .milliseconds(20))
            }
            try await settle()
            check(loader.widget?.channels.prefix(3).compactMap(\.selectedKey) == expected &&
                  frame == panel.frame && !session.pressed, "first \(title) selects \(expected) without dragging")
        }
        try await click("‹", at: 1, expected: ["acc_a", "acc_c", "acc_c"])
        try await click("›", at: 1, expected: ["acc_a", "acc_a", "acc_a"])
        try await click("›", at: 0, expected: ["acc_b", "acc_a", "acc_a"])
        session.begin()
        try await settle()
        check(arrows("‹").isEmpty && arrows("›").isEmpty, "no arrows while editing")
        session.change(.mergeProviderCards(false))
        session.finish()
        try await settle()
        check(arrows("‹").count == 3 && arrows("›").count == 3, "independent switchers")
        try await click("›", at: 2, expected: ["acc_b", "acc_a", "acc_b"])
    }

    static func buttonTests() {
        // End the responder chain here so no context menu is displayed.
        final class Parent: NSView {
            var contexts = 0
            override func rightMouseDown(with event: NSEvent) { contexts += 1 }
        }
        let rect = CGRect(x: 0, y: 0, width: 80, height: 40)
        let panel = NSPanel(contentRect: rect, styleMask: [.borderless, .nonactivatingPanel],
                            backing: .buffered, defer: false)
        let parent = Parent(frame: rect)
        panel.contentView = parent
        let button = OverviewButton.Button(frame: rect)
        parent.addSubview(button)
        var actions = 0
        button.target = button
        button.action = #selector(OverviewButton.Button.invoke)
        button.activate = { actions += 1 }
        func event(_ type: NSEvent.EventType, _ flags: NSEvent.ModifierFlags) -> NSEvent {
            NSEvent.mouseEvent(with: type, location: CGPoint(x: rect.midX, y: rect.midY),
                               modifierFlags: flags, timestamp: ProcessInfo.processInfo.systemUptime,
                               windowNumber: panel.windowNumber, context: nil, eventNumber: 1,
                               clickCount: 1, pressure: type == .leftMouseUp ? 0 : 1)!
        }
        func click(_ flags: NSEvent.ModifierFlags) {
            let down = event(.leftMouseDown, flags)
            // NSButton tracks until mouse-up. Drain the unused up after a context click.
            NSApp.postEvent(event(.leftMouseUp, flags), atStart: true)
            button.mouseDown(with: down)
            _ = NSApp.nextEvent(matching: .leftMouseUp, until: .distantPast, inMode: .default, dequeue: true)
        }
        click([])
        check(actions == 1 && parent.contexts == 0, "ordinary button click only activates")
        button.rightMouseDown(with: event(.rightMouseDown, []))
        check(actions == 1 && parent.contexts == 1, "right click only reaches context responder")
        click(.control)
        check(actions == 1 && parent.contexts == 2, "Control click follows right click")
        click([.shift, .control])
        check(actions == 1 && parent.contexts == 3, "additional modifiers preserve Control click")
    }

    static func toolbarContextTests() {
        final class PassivePanel: NSPanel {
            var input: OverviewInput?
            override var canBecomeKey: Bool { false }
            override func sendEvent(_ event: NSEvent) {
                if input?.handle(event, in: self) != true { super.sendEvent(event) }
            }
        }
        final class MenuHost<Content: View>: NSHostingView<Content> {
            var contexts = 0
            override func rightMouseDown(with event: NSEvent) { contexts += 1 }
        }
        let store = LayoutDefaults()
        let session = OverviewSession(defaults: store)
        let viewport = OverviewViewport()
        session.setSafe(CGRect(x: 0, y: 0, width: 220, height: 300))
        session.begin()
        session.change(.columns(2))
        guard let token = session.editID else { check(false, "missing edit session"); return }
        let plan = session.plan
        let size = CGSize(width: plan.contentWidth, height: plan.headerHeight)
        let rect = CGRect(x: 0, y: 0, width: plan.viewportWidth, height: size.height)
        let toolbar = OverviewToolbar(session: session, token: token)
            .frame(width: size.width, height: size.height)
        let host = MenuHost(rootView: OverviewToolbarScroll(viewport: viewport, size: size, content: toolbar)
            .frame(width: rect.width, height: rect.height))
        let panel = PassivePanel(contentRect: rect, styleMask: [.borderless, .nonactivatingPanel],
                                 backing: .buffered, defer: false)
        panel.input = OverviewInput(session: session, viewport: viewport)
        panel.contentView = host
        // AppKit dispatches SwiftUI button gestures only in an ordered window.
        panel.alphaValue = 0
        panel.ignoresMouseEvents = true
        panel.setFrameOrigin(CGPoint(x: -50000, y: -50000))
        panel.order(.below, relativeTo: 0)
        defer { panel.orderOut(nil) }
        host.layoutSubtreeIfNeeded()
        guard let scroll = viewport.toolbarHost?.enclosingScrollView else {
            check(false, "missing toolbar scroll view")
            return
        }
        scroll.contentView.scroll(to: CGPoint(x: size.width - rect.width, y: 0))
        scroll.reflectScrolledClipView(scroll.contentView)
        // The Done button is centered 22 pt from the trailing edge at the end of the scroll.
        let point = CGPoint(x: rect.maxX - 22, y: rect.midY)
        func send(_ type: NSEvent.EventType, _ flags: NSEvent.ModifierFlags) {
            NSApp.sendEvent(NSEvent.mouseEvent(with: type, location: point, modifierFlags: flags,
                timestamp: ProcessInfo.processInfo.systemUptime, windowNumber: panel.windowNumber,
                context: nil, eventNumber: 1, clickCount: 1, pressure: type == .leftMouseDown ? 1 : 0)!)
        }
        send(.leftMouseDown, .control)
        check(host.contexts == 1 && store.writes == 0, "Control down requests the root menu once")
        send(.leftMouseUp, .control)
        check(host.contexts == 1 && session.editing && session.canUndo && store.writes == 0,
              "even a delivered Control up must preserve the draft")
        send(.leftMouseDown, [])
        send(.leftMouseUp, [])
        check(!session.editing && store.writes == 1 && OverviewSession(defaults: store).layout.preferredColumns == 2,
              "ordinary Done still commits the same draft once")
        check(!panel.isKeyWindow && !NSApp.isActive, "toolbar input stays isolated")
    }

    static func modelTests() {
        let a = CardID.channel("a"), b = CardID.channel("b"), c = CardID.channel("c"), d = CardID.channel("d")
        let ids = [a, b, c, d]
        let group = OverviewLayout.Group(id: UUID(), name: "常用")
        var layout = OverviewLayout()
        let inputs: [CardID] = [a, b, a, .channel(" "), .channel("ao-bridge"), .ao]
        check(layout.project(inputs).flatMap(\.cards) == [a,b,.channel("ao-bridge"),.ao], "typed, first valid ID")
        layout.order = ids
        let moved = layout.apply(.move(d, nil, .before(c)), visible: [a,c,d])
        check(moved.project(ids).flatMap(\.cards) == [a,b,d,c], "absent B keeps position")
        check(layout.apply(.move(c, nil, .after(a)), visible: [a,c,d]) == layout, "no visible move")
        check(layout.apply(.move(c, nil, .before(c)), visible: ids) == layout, "self drop")
        layout = layout.apply(.add(group), visible: ids)
        check(layout.project(ids).map(\.title) == [nil], "hide empty groups in browse")
        check(layout.project(ids, editing: true).map(\.title) == ["常用","未分组"], "empty drop zones")
        layout = layout.apply(.move(b, group.id, .end), visible: ids)
        check(layout.project(ids).map(\.cards) == [[b],[a,c,d]], "move into empty group")
        layout = layout.apply(.move(d, group.id, .before(b)), visible: ids)
        check(layout.project(ids).map(\.cards) == [[d,b],[a,c]], "cross group before")
        layout = layout.apply(.move(d, group.id, .after(b)), visible: ids)
        check(layout.project(ids).map(\.cards) == [[b,d],[a,c]], "same group after")
        layout = layout.apply(.move(b, nil, .end), visible: ids)
        check(layout.project(ids).map(\.cards) == [[d],[a,c,b]], "return ungrouped")
        check(layout.apply(.move(b, group.id, .after(a)), visible: ids) == layout, "wrong group")
        check(layout.apply(.move(b, group.id, .after(d)), visible: [b]) == layout, "lost anchor")
        check(layout.apply(.move(b, UUID(), .end), visible: ids) == layout, "lost group")
        check(layout.apply(.move(b, group.id, .end), visible: [d]) == layout, "lost source")
        for _ in 0..<10 {
            let two = layout.apply(.columns(2), visible: ids)
            check(two.groups == layout.groups && two.membership == layout.membership && two.order == layout.order,
                  "grouped columns only")
            check(two.apply(.columns(3), visible: ids) == layout, "grouped round trip")
        }
        let renamed = layout.apply(.rename(group.id, "  自定义 "), visible: ids)
        check(renamed.groups.first?.name == "自定义" && renamed.groups.first?.id == group.id, "rename")
        for name in ["", " \t", "未分组", " 常用", "a\nb", String(repeating: "卡", count: 21)] {
            check(layout.apply(.add(.init(id: UUID(), name: name)), visible: ids) == layout, "reject invalid name")
        }
        let removed = layout.apply(.delete(group.id), visible: [b])
        check(removed.groups.isEmpty && removed.membership.isEmpty && removed.order == layout.order, "delete hidden members")
        for count in [0,1,7,8,9] {
            let batch = (0..<count).map { CardID.channel(String($0)) }
            check(layout.project(batch).flatMap(\.cards) == batch, "new IDs \(count)")
        }
    }

    static func preferenceTests() throws {
        let store = LayoutDefaults()
        let a = CardID.channel("A"), b = CardID.channel("B"), c = CardID.channel("C"), d = CardID.channel("D")
        let ids = [a,b,c,d]
        let group = OverviewLayout.Group(id: UUID(), name: "工作")
        let custom = OverviewLayout(preferredColumns: 2, order: [d,c,b,a], groups: [group], membership: [a:group.id])
        var three = custom
        three.preferredColumns = 3
        for seed in [nil, nil, custom, three] as [OverviewLayout?] {
            let data = try seed.map { try JSONEncoder().encode($0) }
            store.raw = data
            for exit in 0..<6 {
                store.values.removeValue(forKey: "aiqh.collapsed")
                let state = HUDState(defaults: store)
                let editor = state.overview
                editor.receive(ids, loaded: true)
                check(editor.layout == (seed ?? OverviewLayout()), "restore layout")
                if seed?.preferredColumns == 3 {
                    editor.setSafe(CGRect(x: 0, y: 0, width: 541, height: 900))
                    check(editor.plan.columns == 2, "temporarily narrow")
                    editor.setSafe(CGRect(x: 0, y: 0, width: 542, height: 900))
                    check(editor.plan.columns == 3, "restored preferred width")
                }
                editor.begin()
                editor.change(.columns(seed?.preferredColumns == 2 ? 3 : 2))
                editor.change(.add(.init(id: UUID(), name: "临时")))
                editor.change(.move(c, editor.layout.groups.last?.id, .end))
                switch exit {
                case 0: editor.cancel()
                case 1: editor.escape()
                case 2: state.leaveOverview()
                case 3: state.collapsed = true
                case 4: state.activePage = .aoPacing
                default: state.leaveOverview()
                }
                check(!editor.editing && editor.layout == (seed ?? OverviewLayout()), "exit restores browse \(exit)")
                check(store.raw == data && store.writes == 0, "cancel preserves bytes")
            }
            store.set(80.0, forKey: "aiqh.hudOriginV2.x")
            store.set(-20.0, forKey: "aiqh.hudOriginV2.y")
        }
        store.raw = nil
        let editor = OverviewSession(defaults: store)
        editor.receive(ids, loaded: true)
        editor.begin()
        editor.change(.move(d,nil,.before(c)))
        editor.undo()
        editor.finish()
        check(store.writes == 0, "undo all no write")
        editor.begin()
        editor.change(.columns(2))
        editor.finish()
        check(store.writes == 1 && editor.layout.order.isEmpty, "columns do not pin input order")
        editor.begin()
        editor.change(.add(group))
        editor.receive([a,c,d], loaded: true)
        editor.change(.move(d,nil,.before(c)))
        editor.receive(ids, loaded: true)
        check(editor.layout.order == [a,b,d,c], "preserved missing card")
        editor.undo()
        check(editor.sections.flatMap(\.cards) == ids, "undo missing case")
        editor.change(.move(c, group.id, .end))
        editor.finish()
        let restored = OverviewSession(defaults: store)
        restored.receive(ids, loaded: true)
        check(store.writes == 2 && restored.layout == editor.layout && restored.sections.map(\.cards) == [[c],[a,b,d]], "save reload")
        restored.begin()
        restored.receive([.ao]+ids, loaded: true)
        restored.finish()
        check(store.writes == 2 && restored.layout.order.last == .ao, "refresh no save")
        restored.begin()
        restored.change(.columns(3))
        store.fail = true
        restored.finish()
        check(restored.editing && restored.warning != nil, "failed write keeps draft")
        store.fail = false
        restored.finish()
        check(!restored.editing && restored.layout.preferredColumns == 3, "retry")
        var broken = custom
        broken.groups.append(group)
        var unknown = custom
        unknown.version = 42
        for raw in try [Data([255]), JSONEncoder().encode(unknown), JSONEncoder().encode(broken)] {
            store.raw = raw
            let bad = OverviewSession(defaults: store)
            check(bad.warning != nil && bad.layout == OverviewLayout(), "bad data fallback")
            bad.begin()
            bad.change(.columns(2))
            bad.finish()
            check(bad.editing && store.raw == raw, "bad data write protected")
            bad.reset()
            bad.undo()
            bad.finish()
            check(store.raw == raw, "undo reset protects bytes")
            bad.reset()
            bad.finish()
            check(!bad.editing && bad.warning == nil && store.raw != raw, "explicit reset")
        }
        var heal = custom
        heal.preferredColumns = 8
        heal.order = [a,b,a]
        heal.membership = [a:UUID()]
        store.raw = try JSONEncoder().encode(heal)
        let healed = OverviewSession(defaults: store).layout
        check(healed.preferredColumns == 3 && healed.order == [a,b] && healed.membership.isEmpty, "repair fields")
    }

    static func mergedLayoutTests() throws {
        let gemini = CardID.channel("agy-gemini"), claude = CardID.channel("agy-claude")
        let codex = CardID.channel("codex"), kimi = CardID.channel("kimi")
        let group = OverviewLayout.Group(id: UUID(), name: "御三家")
        let ids = [codex, claude, kimi, gemini, .ao]
        let area = CGRect(x: 0, y: 0, width: 900, height: 900)
        let original = OverviewLayout(preferredColumns: 2, order: ids, groups: [group],
                                      membership: [codex: group.id, claude: group.id, gemini: group.id])
        var legacy = try JSONSerialization.jsonObject(with: JSONEncoder().encode(original)) as! [String: Any]
        legacy.removeValue(forKey: "mergeProviderCards")
        let store = LayoutDefaults()
        store.raw = try JSONSerialization.data(withJSONObject: legacy)
        let session = OverviewSession(defaults: store)
        session.receive(ids, loaded: true)
        session.setSafe(area)
        check(session.layout == original && store.writes == 0, "legacy group and order restored without rewriting")
        check(session.plan.slots.count == 4 && session.plan.slots[1].frame == CGRect(x: 0, y: 132, width: 332, height: 94),
              "legacy layout merges by default and wraps")
        check(session.plan.slots.first { $0.id == claude }?.pairedID == gemini, "reverse order preserved")
        session.begin()
        session.change(.mergeProviderCards(false))
        check(session.plan.slots.count == 5 && session.canUndo && store.writes == 0, "split draft")
        session.undo()
        check(session.layout == original && session.plan.slots.count == 4, "undo split")
        let paired = session.plan.slots[1].frame
        let start = CGPoint(x: paired.maxX - 10, y: paired.midY)
        let target = session.plan.slots.last!.frame
        let end = CGPoint(x: target.maxX - 10, y: target.midY)
        check(session.press(start), "press right half")
        session.release(end)
        check(session.layout.order == [codex, kimi, .ao, claude, gemini] &&
              session.sections.last?.cards == [kimi, .ao, claude, gemini], "move both to another group")
        session.undo()
        check(session.press(start), "press pair again")
        session.drag(end)
        session.receive(ids.filter { $0 != gemini }, loaded: true)
        session.release(end)
        check(session.layout == original && session.plan.slots.allSatisfy { $0.pairedID == nil }, "lost partner cancels drop")
        session.receive(ids, loaded: true)
        session.change(.mergeProviderCards(false))
        session.finish()
        check(!OverviewSession(defaults: store).layout.mergeProviderCards && store.writes == 1, "split persisted")
        session.toggleMergeProviderCards()
        check(!session.editing && OverviewSession(defaults: store).layout == original && store.writes == 2,
              "menu toggle preserves layout")
        var separate = original
        separate.membership[gemini] = nil
        let split = separate.measure(sections: separate.project(ids), empty: false, editing: false, safe: area)
        check(split.slots.count == 5 && split.slots.allSatisfy { $0.frame.size == OverviewPlan.card }, "different groups")
        for columns in [2, 3] {
            for prefix in [[], [codex], [codex, kimi]] {
                let cards = prefix + [claude, .ao, gemini]
                let layout = OverviewLayout(preferredColumns: columns)
                let plan = layout.measure(sections: layout.project(cards), empty: false, editing: true, safe: area)
                check(plan.size.width == (columns == 2 ? 356 : 526), "panel width")
                check(plan.slots.map(\.id) == prefix + [claude, .ao], "one slot in source order")
                let wide = plan.slots[prefix.count]
                let wrap = prefix.count + 2 > columns
                let x = wrap ? CGFloat(0) : CGFloat(prefix.count) * 170
                check(wide.frame == CGRect(x: x, y: wrap ? 102 : 0, width: 332, height: 94), "double span and wrap")
                for slot in plan.slots {
                    check(slot.frame.height == 94 && slot.frame.maxX <= plan.contentWidth &&
                          slot.frame.maxY <= plan.contentHeight, "slot within content")
                    check(!plan.slots.contains { $0.id != slot.id && $0.frame.intersects(slot.frame) }, "no overlap")
                    check(!plan.tails.contains { $0.frame.intersects(slot.frame) }, "drop targets clear")
                }
            }
        }
    }

    static func geometryTests() {
        let ids = (0..<8).map { CardID.channel(String($0)) }
        let main = CGRect(x: 0, y: 52, width: 1470, height: 871)
        let other = CGRect(x: -290, y: 956, width: 1920, height: 1080)
        var model = OverviewLayout()
        func size(_ area: CGRect) -> CGSize {
            model.measure(sections: model.project(ids), empty: false, editing: false, safe: area).size
        }
        for _ in 0..<10 {
            check(size(main) == CGSize(width: 526, height: 344), "three columns")
            model = model.apply(.columns(2), visible: ids)
            check(size(main) == CGSize(width: 356, height: 446), "two columns")
            model = model.apply(.columns(3), visible: ids)
            check(model.project(ids).flatMap(\.cards) == ids, "stable order on toggle")
        }
        for (width, result) in [(371,355),(372,356),(541,356),(542,526)] {
            let area = CGRect(x: 10, y: -100, width: width, height: 300)
            check(size(area) == CGSize(width: result, height: 286), "R=\(width)")
        }
        check(size(main).width == 526, "restore width")
        for (counts, height) in [([4,4],506),([3,3,2],434)] {
            model = OverviewLayout()
            var index = 0
            for n in counts {
                let group = OverviewLayout.Group(id: UUID(), name: String(index))
                model.groups.append(group)
                for card in ids[index..<(index+n)] { model.membership[card] = group.id }
                index += n
            }
            check(size(main).height == CGFloat(height), "group rows \(counts)")
        }
        model = OverviewLayout()
        check(HUDWindowPosition().frame(size: size(main), safe: main) == CGRect(x: 8, y: 383, width: 526, height: 344), "default")
        var pos = HUDWindowPosition()
        pos.top = CGPoint(x: 1900,y: 0)
        check(pos.frame(size: size(main), safe: main).origin == CGPoint(x: 936,y: 56), "right bottom")
        check(pos.frame(size: size(other), safe: other).origin == CGPoint(x: 1096,y: 960), "secondary")
        pos.top = CGPoint(x: 1080,y: 860)
        _ = pos.frame(size: size(main), safe: main)
        check(pos.frame(size: CGSize(width: 356,height: 446), safe: main).minX == 1080, "no clamp drift")
        let store = LayoutDefaults()
        store.set(-200.0, forKey: "aiqh.hudOriginV2.x")
        store.set(1250.0, forKey: "aiqh.hudOriginV2.y")
        let legacy = HUDWindowPosition(defaults: store)
        check(legacy.frame(size: size(other), safe: other).origin == CGPoint(x: -200,y: 1250), "legacy V2")
        legacy.persist(CGRect(x: -200, y: 1250, width: 356, height: 446), defaults: store)
        check(HUDWindowPosition(defaults: store).frame(size: size(other), safe: other).maxY == 1696, "V3")
        store.set(1200.0, forKey: "aiqh.hudOriginV2.y")
        check(HUDWindowPosition(defaults: store).frame(size: size(other), safe: other).minY == 1200, "ignore mismatched V3")
    }

    static func dragTests() {
        let a = CardID.channel("A"), b = CardID.channel("B"), c = CardID.channel("C"), d = CardID.channel("D")
        let ids = [a,b,c,d]
        let store = LayoutDefaults()
        let editor = OverviewSession(defaults: store)
        editor.receive(ids, loaded: true)
        editor.begin()
        let first = CGPoint(x: 50,y: 30)
        let afterC = CGPoint(x: 490,y: 30)
        let original = editor.plan
        check(editor.press(first), "lock before screen change")
        editor.drag(afterC)
        editor.setSafe(CGRect(x: -290, y: 956, width: 1920, height: 1080))
        editor.release(afterC)
        check(!editor.pressed && editor.preview == nil && editor.layout.order.isEmpty, "screen change aborts")
        check(editor.press(first), "lock source")
        editor.drag(CGPoint(x: 53,y: 30))
        check(!editor.dragging, "three pt")
        editor.drag(CGPoint(x: 54,y: 30))
        check(editor.dragging, "four pt")
        editor.release(nil)
        check(editor.layout.order.isEmpty && !editor.canUndo, "outside")
        for lost in [a,c] {
            _ = editor.press(first)
            editor.drag(afterC)
            check(editor.preview != nil, "insertion feedback")
            editor.receive(ids.filter { $0 != lost }, loaded: true)
            editor.receive(ids, loaded: true)
            editor.release(afterC)
            check(editor.layout.order.isEmpty && editor.preview == nil, "transient loss invalidates")
        }
        _ = editor.press(first)
        editor.drag(afterC)
        editor.receive([a,c,d,.ao], loaded: true)
        check(editor.plan == original && editor.layout.order.isEmpty, "freeze slots until up")
        editor.release(afterC)
        check(editor.layout.order == [b,c,a,d,.ao], "unrelated churn")
        editor.undo()
        editor.receive(ids, loaded: true)
        _ = editor.press(first)
        editor.drag(afterC)
        editor.escape()
        check(editor.editing && editor.preview == nil && !editor.dragging, "escape drag")
        editor.startNaming(nil)
        check(!editor.press(first), "name entry disables drag")
        editor.escape()
        check(editor.editing && editor.naming == nil, "escape name")
        check(editor.editID != nil, "edit still active")
        let old = editor.editID ?? UUID()
        editor.escape()
        editor.begin()
        editor.perform(old) { editor.change(.columns(2)) }
        editor.release(afterC)
        check(editor.layout == OverviewLayout() && store.writes == 0, "stale actions isolated")
        var layouts = 0
        editor.onLayout = { layouts += 1 }
        for _ in 0..<100 { editor.receive(ids, loaded: true) }
        check(layouts == 0 && store.writes == 0, "value-only stability")
        editor.receive([a,b,c,.ao], loaded: true)
        check(layouts == 1 && editor.plan.slots.last?.id == .ao, "same count changed ID")
        editor.receive([.ao], loaded: false)
        check(!editor.plan.emptyMessage && editor.plan.slots.count == 1, "nil plus AO")
        editor.receive([.ao], loaded: true)
        check(editor.plan.emptyMessage && editor.plan.slots.count == 1, "empty plus AO")
        editor.receive([], loaded: true)
        check(editor.plan.emptyMessage && editor.plan.slots.isEmpty, "no plugin")
    }

    // A fresh process must recover the committed value, not an in-memory draft.
    static func restartTest() throws {
        let suite = "test.overview." + UUID().uuidString
        guard let defaults = UserDefaults(suiteName: suite) else { check(false, "temporary defaults"); return }
        defer { defaults.removePersistentDomain(forName: suite) }
        let editor = OverviewSession(defaults: defaults)
        editor.receive([.channel("a"),.channel("b"),.ao], loaded: true)
        editor.begin()
        let group = OverviewLayout.Group(id: UUID(), name: "已保存")
        editor.change(.columns(2))
        editor.change(.add(group))
        editor.change(.move(.channel("a"), group.id, .end))
        editor.finish()
        check(!editor.editing && defaults.synchronize(), "flush test suite")
        let task = Process()
        task.executableURL = URL(fileURLWithPath: CommandLine.arguments[0])
        task.arguments = ["--read-layout", suite]
        try task.run()
        task.waitUntilExit()
        check(task.terminationStatus == 0, "another process restores saved layout")
    }

    static func readBack(_ suite: String) -> Bool {
        guard suite.hasPrefix("test.overview."), let defaults = UserDefaults(suiteName: suite) else { return false }
        let session = OverviewSession(defaults: defaults)
        session.receive([.channel("a"),.channel("b"),.ao], loaded: true)
        return session.layout.preferredColumns == 2 && session.layout.groups.map(\.name) == ["已保存"]
            && session.layout.order == [.channel("b"),.ao,.channel("a")]
            && session.sections.map(\.cards) == [[.channel("a")],[.channel("b"),.ao]]
    }

    struct EmptyAccounts: TOTPAccountStoring {
        func list() async throws -> [SavedTOTPAccountSummary] { [] }
        func load(id: UUID) async throws -> SavedTOTPAccount? { nil }
        func save(_ account: SavedTOTPAccount) async throws { fatalError() }
        func delete(id: UUID) async throws { fatalError() }
    }

    // Use the actual root and AppKit content-size measurement. Stub every page store.
    // The login page is intentionally excluded because creating its web view navigates.
    static func rootTests(loader: DataLoader, directory: URL) async throws {
        let store = LayoutDefaults()
        store.raw = try JSONEncoder().encode(OverviewLayout(mergeProviderCards: false))
        let state = HUDState(defaults: store)
        state.observeOverview(loader)
        let root = HUDRootView(loader: loader, state: state,
            toolboxModel: ToolboxModel(store: ToolboxStore(fileURL: directory.appendingPathComponent("tools.json"))),
            totpModel: TOTPModel(store: EmptyAccounts()),
            daemonSettingsModel: DaemonSettingsModel(
                store: DaemonConfigStore(fileURL: directory.appendingPathComponent("daemon.json")), snapshotURL: nil))
        let host = DraggableHostingView(rootView: root)
        let panel = HUDPanel(contentRect: CGRect(x: 0, y: 0, width: 526, height: 344),
                            styleMask: [.borderless, .nonactivatingPanel], backing: .buffered, defer: false)
        panel.contentView = host
        panel.isMovableByWindowBackground = true
        OverviewInput(session: state.overview, viewport: state.viewport).attach(to: panel)
        defer { panel.contentView = nil }
        func measure(_ name: String, _ width: CGFloat, _ height: CGFloat? = nil) async throws {
            var size = CGSize.zero
            for _ in 0..<50 {
                try await Task.sleep(for: .milliseconds(20))
                host.layoutSubtreeIfNeeded()
                size = host.fittingSize
                if size.width == width && size.height > 0 && (height == nil || height == size.height) { break }
            }
            print("mounted", name, size)
            check(size.width == width && size.height > 0 && (height == nil || height == size.height), name)
            if size.width > 0 && size.height > 0 { panel.setContentSize(size) }
            host.layoutSubtreeIfNeeded()
        }
        try await measure("root",526,344)
        state.overview.begin()
        state.overview.change(.columns(2))
        try await measure("editing",356,452)
        state.collapsed = true
        try await measure("capsule with reset times",368,60)
        state.collapsed = false
        try await measure("back",526,344)
        for page in [HUDPage.aoPacing,.toolbox,.totp,.daemonSettings] {
            state.overview.begin()
            state.overview.change(.columns(2))
            state.activePage = page
            try await measure(String(describing:page),356)
            state.activePage = .overview
            try await measure("return",526,344)
            check(!state.overview.editing && store.writes == 0, "no edits leaked")
        }
        state.activePage = .tool(UUID())
        try await measure("tool-shell", WebToolSize.standard.cgSize.width, WebToolSize.standard.cgSize.height)
        state.activePage = .overview
        state.overview.setSafe(CGRect(x: 0,y: 0,width: 541,height: 871))
        try await measure("narrow",356,446)
        for width: CGFloat in [371, 220] {
            state.overview.setSafe(CGRect(x: 0, y: 0, width: width, height: 300))
            try await measure("clipped header", width - 16, 286)
            guard let edit = descendants(host).compactMap({ $0 as? OverviewButton.Button })
                    .first(where: { $0.title == "编辑布局" }),
                  let header = edit.enclosingScrollView, let parent = host.superview else {
                check(false, "missing scrollable header at \(width)")
                continue
            }
            let body = state.viewport.scrollView
            let before = body?.documentVisibleRect
            let end = state.overview.plan.contentWidth - state.overview.plan.viewportWidth
            header.contentView.scroll(to: CGPoint(x: end, y: 0))
            header.reflectScrolledClipView(header.contentView)
            let center = CGPoint(x: edit.bounds.midX, y: edit.bounds.midY)
            check(host.hitTest(edit.convert(center, to: parent)) === edit, "immediate header hit at \(width)")
            check(header.documentVisibleRect.minX == end && end > 0, "header scrolls at \(width)")
            check(body != nil && body?.documentVisibleRect == before, "body stays in place at \(width)")
        }
        check(!panel.isVisible && !NSApp.isActive && store.writes == 0, "isolated root")
    }

    static func main() {
        if CommandLine.arguments.count == 3, CommandLine.arguments[1] == "--read-layout" {
            exit(readBack(CommandLine.arguments[2]) ? 0 : 1)
        }
        NSApplication.shared.setActivationPolicy(.prohibited)
        // Native button tracking runs a nested event loop. Keep processing the async
        // snapshot reload and the rest of the suite after the first mouse-up.
        Task { @MainActor in
            do {
                try await runTests()
                exit(0)
            } catch {
                print("Overview tests failed:", error)
                exit(1)
            }
        }
        NSApp.run()
        exit(1)
    }

    static func runTests() async throws {
        try restartTest()
        try mergedLayoutTests()
        dragTests()
        geometryTests()
        try preferenceTests()
        modelTests()
        let dir = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        try FileManager.default.createDirectory(at: dir, withIntermediateDirectories: true)
        defer { try? FileManager.default.removeItem(at: dir) }
        let loader = try await fixture(dir)
        defer { loader.stop() }
        try await cardAlignmentTests(loader: loader)
        try await rootTests(loader: loader, directory: dir)
        try await switcherTests(in: dir.appendingPathComponent("switching"))
        let store = LayoutDefaults()
        store.raw = try JSONEncoder().encode(OverviewLayout(mergeProviderCards: false))
        let state = HUDState(defaults: store)
        state.observeOverview(loader)
        let panel = HUDPanel(contentRect: CGRect(x: 0, y: 0, width: 526, height: 344),
                            styleMask: [.borderless, .nonactivatingPanel], backing: .buffered, defer: false)
        panel.isMovableByWindowBackground = true
        OverviewInput(session: state.overview, viewport: state.viewport).attach(to: panel)
        let host = DraggableHostingView(rootView: ExpandedCard(loader: loader, state: state).fixedSize())
        panel.contentView = host
        defer { panel.contentView = nil }
        let size = host.fittingSize
        panel.setContentSize(size)
        try await Task.sleep(for: .milliseconds(120))
        host.layoutSubtreeIfNeeded()
        let edit = descendants(host).compactMap { $0 as? NSButton }.first { $0.title == "编辑布局" }
        print("8 cards:", size, "edit:", edit != nil)
        check(size == CGSize(width: 526, height: 344), "three columns")
        check(edit?.isHiddenOrHasHiddenAncestor == false, "edit button")
        func preview(_ suffix: String) throws {
            if let output = ProcessInfo.processInfo.environment["HUD_TEST_PREVIEW"],
               let image = host.bitmapImageRepForCachingDisplay(in: host.bounds) {
                host.cacheDisplay(in: host.bounds, to: image)
                try image.representation(using: .png, properties: [:])!.write(to: URL(fileURLWithPath: output + suffix))
            }
        }
        try preview("")
        let session = state.overview
        let channels = session.visible
        guard channels.count == 8, let snapshot = loader.widget else { exit(1) }
        let a = snapshot.channels[0]
        let duplicate = ChannelQuota(id: a.id, name: "duplicate", gauges: [], subText: nil,
                                     detailTooltip: nil, isStale: false)
        let other = ChannelQuota(id: "ao-bridge", name: a.name, gauges: [], subText: nil,
                                 detailTooltip: nil, isStale: false)
        let cards = OverviewCards(WidgetSnapshot(generatedAt: nil, channels: [a, duplicate, other]), ao: true)
        check(cards.channels[a.id] == a && cards.ids == [.channel(a.id),.channel("ao-bridge"),.ao], "adapter identities")
        let count = FixtureBridge.requests.count
        var navigations = 0
        state.onConnectWorkBuddy = { navigations += 1 }
        state.onRefresh = { navigations += 1 }
        func settle() async throws {
            try await Task.sleep(for: .milliseconds(55))
            panel.setContentSize(host.fittingSize)
            host.layoutSubtreeIfNeeded()
            try await Task.sleep(for: .milliseconds(40))
        }
        func mouse(_ type: NSEvent.EventType, _ x: CGFloat, _ y: CGFloat) {
            let point = CGPoint(x: 12+x, y: panel.frame.height - 42-y)
            let event = NSEvent.mouseEvent(with: type, location: point, modifierFlags: [], timestamp: 0,
                                           windowNumber: panel.windowNumber, context: nil, eventNumber: 0,
                                           clickCount: 1, pressure: 1)!
            panel.sendEvent(event)
        }
        edit?.performClick(nil)
        try await settle()
        check(session.editing && !panel.isMovableByWindowBackground, "native button enters editor")
        check(host.fittingSize == CGSize(width: 526, height: 350), "editor measured")
        let frame = panel.frame
        mouse(.leftMouseDown, 50, 30)
        mouse(.leftMouseDragged, 53, 30)
        check(session.pressed && !session.dragging, "panel three pt")
        mouse(.leftMouseDragged, 54, 30)
        check(session.dragging, "panel four pt")
        mouse(.leftMouseDragged, 490, 30)
        check(session.preview != nil && session.layout.order.isEmpty, "panel preview")
        mouse(.leftMouseUp, 490, 30)
        check(session.layout.order == [channels[1], channels[2], channels[0]] + Array(channels.dropFirst(3)), "panel drop")
        check(panel.frame == frame && state.activePage == .overview, "drag does not navigate or move")
        session.undo()
        session.startNaming(nil)
        if let id = session.naming?.id {
            session.updateName("未分组", token: id)
            session.submitName(id)
            check(session.naming?.error != nil && session.layout.groups.isEmpty, "invalid name stays")
            session.updateName("测试组", token: id)
            session.submitName(id)
            session.updateName("过期", token: id)
        }
        try await settle()
        check(session.layout.groups.first?.name == "测试组" && session.naming == nil, "name submission")
        mouse(.leftMouseDown, 30, 120)
        mouse(.leftMouseDragged, 60, 44)
        mouse(.leftMouseUp, 60, 44)
        check(session.sections.first?.cards == [channels[0]], "panel empty group")
        try await settle()
        try preview(".edit.png")
        session.cancel()
        try await settle()
        check(!session.editing && panel.isMovableByWindowBackground && panel.becomesKeyOnlyIfNeeded, "restore browsing")
        session.setSafe(CGRect(x: -290,y: 956,width: 541,height: 871))
        try await settle()
        check(host.fittingSize == CGSize(width: 356, height: 446), "two-column mounted")
        let narrowEdit = descendants(host).compactMap { $0 as? NSButton }.first { $0.title == "编辑布局" }
        check(narrowEdit?.frame.width == 44 && narrowEdit?.isHiddenOrHasHiddenAncestor == false, "paused two-column edit")
        try preview(".two.png")
        narrowEdit?.performClick(nil)
        try await settle()
        check(session.plan.columns == 2 && session.layout.preferredColumns == 3, "fallback does not overwrite")
        try preview(".two-edit.png")
        session.setSafe(CGRect(x: 0,y: 52,width: 542,height: 300))
        try await settle()
        check(host.fittingSize == CGSize(width: 526, height: 286), "limited viewport")
        try preview(".clipped.png")
        mouse(.leftMouseDown, 50, 40)
        mouse(.leftMouseDragged, 305, 230)
        check(session.pressed && session.dragging, "scroll canvas locks source")
        for _ in 0..<50 {
            if (state.viewport.document?.visibleRect.maxY ?? 0) >= 298 { break }
            try await Task.sleep(for: .milliseconds(25))
        }
        print("edge now", state.viewport.document?.visibleRect as Any, session.preview as Any)
        let last = session.plan.slots.last
        check(last?.id == .ao && state.viewport.visible.contains(last?.frame ?? .null), "edge reveals last card")
        mouse(.leftMouseUp, 305, 230)
        check(session.layout.order.last == channels.first, "scrolled drop after AO")
        session.undo()
        mouse(.leftMouseDown, 50, 40)
        mouse(.leftMouseDragged, 280, 50)
        let escape = NSEvent.keyEvent(with: .keyDown, location: .zero, modifierFlags: [], timestamp: 0,
                                     windowNumber: panel.windowNumber, context: nil, characters: "\u{1b}",
                                     charactersIgnoringModifiers: "\u{1b}", isARepeat: false, keyCode: 53)!
        panel.sendEvent(escape)
        mouse(.leftMouseUp, 280, 50)
        check(session.editing && !session.pressed && session.layout.order.isEmpty, "panel escape consumes old up")
        panel.sendEvent(escape)
        check(!session.editing, "top-level escape")
        session.setSafe(CGRect(x: 0,y: 0,width: 371,height: 300))
        try await settle()
        check(host.fittingSize == CGSize(width: 355, height: 286), "horizontal scroll viewport")
        session.setSafe(CGRect(x: 0,y: 0,width: 100,height: 110))
        try await settle()
        check(host.fittingSize == CGSize(width: 84, height: 96), "extreme viewport")
        check(navigations == 0 && FixtureBridge.requests.count == count, "no editing side effects")
        session.setSafe(CGRect(x: 0, y: 52, width: 1470, height: 871))
        try await settle()
        func link(_ x: CGFloat, _ y: CGFloat) -> NSButton? {
            let point = CGPoint(x: 12+x, y: panel.frame.height - 36-y)
            guard let parent = host.superview else { return nil }
            return host.hitTest(parent.convert(point, from: nil)) as? NSButton
        }
        check(link(70, 40) == nil, "ordinary card has no link")
        let work = link(70, 245)
        let ao = link(240, 245)
        check(work?.frame.size == CGSize(width: 162, height: 94) && ao?.frame.size == work?.frame.size, "measured card targets")
        work?.performClick(nil)
        check(navigations == 1 && state.activePage == .overview, "WorkBuddy click once")
        ao?.performClick(nil)
        check(state.activePage == .aoPacing && navigations == 1, "AO click once")
        let down = NSEvent.mouseEvent(with: .leftMouseDown, location: CGPoint(x: 40,y: 250), modifierFlags: [],
                                      timestamp: 0, windowNumber: panel.windowNumber, context: nil, eventNumber: 1,
                                      clickCount: 1, pressure: 1)!
        for page in [HUDPage.aoPacing, .toolbox, .totp, .daemonSettings, .tool(UUID()), .workbuddyAuth, .overview] {
            state.activePage = page
            check(panel.intercept?(escape) == false && panel.intercept?(down) == false, "non-editor input passthrough")
        }
        state.collapsed = true
        check(panel.intercept?(down) == false, "capsule passthrough")
        check(!panel.isVisible && !NSApp.isActive, "offscreen and inactive")
        // Run synchronous NSButton event tracking after the async hosting checks.
        toolbarContextTests()
        buttonTests()
        print("Overview: \(checks - failures)/\(checks)")
        if failures > 0 { exit(1) }
    }
}
