import AppKit
import SwiftUI

@main @MainActor
struct PeriodColorsTests {
    typealias Store = PeriodColorStore
    typealias Meta = DaemonProviderMeta
    static let plum = PeriodRGB(hex: "#bc247a")!
    static let jade = PeriodRGB(hex: "#008A65")!

    static func main() async throws {
        if CommandLine.arguments.contains("--read-colors") {
            let store = Store(fileURL: URL(fileURLWithPath: CommandLine.arguments.last!))
            precondition(store.customColor(channelID: "North", key: "quarter") == jade)
            precondition(store.customColor(channelID: "north", key: "quarter") == plum)
            return
        }
        NSApplication.shared.setActivationPolicy(.prohibited)
        let dir = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        try FileManager.default.createDirectory(at: dir, withIntermediateDirectories: true)
        defer { try? FileManager.default.removeItem(at: dir) }
        try preferences(dir.appendingPathComponent("display/colors.json"))
        try await settings(dir)
        print("PeriodColorsTests: ordered IDs, restart, damage, rollback, 16x8 scroll, resets and panel ownership passed")
    }

    static func preferences(_ url: URL) throws {
        let fm = FileManager.default
        let store = Store(fileURL: url)
        precondition(!store.hasAnyCustomization && !store.isDamaged && !fm.fileExists(atPath: url.path))
        let defaults = Meta.builtInDefaults
        precondition(defaults.count == 6)
        let declared = Store.declaredPeriods(in: defaults)
        precondition(Set(declared.map(\.id)) == ["month", "week", "day", "5h"] && declared.count == 4)
        precondition(Store.declaredPeriods(in: []) == declared)
        var legacy = defaults[0]
        legacy.channels = []
        let id = legacy.channelIDs[0]
        precondition(Store.declaredPeriods(for: id, in: legacy) == defaults[0].channels[0].periods)
        precondition(Store.periodKey(periodID: nil, label: "月") == "month")
        precondition(Store.periodKey(periodID: "custom", label: "月") == "custom")
        try store.setGlobalColor(plum, periodID: "quarter")
        try store.setChannelColor(jade, channelID: "North", periodID: "quarter")
        let quarter = Meta.Period(id: "quarter", label: "季")
        let decoy = Meta.Period(id: "custom", label: "月")
        var plugin = legacy
        plugin.channels = [
            Meta.Channel(id: "North", name: "同名", periods: [quarter, decoy], icon: ""),
            Meta.Channel(id: "north", name: "同名", periods: [decoy, quarter], icon: "")
        ]
        precondition(Store.declaredPeriods(in: [plugin]) == [quarter, decoy])
        plugin.channels.reverse()
        precondition(Store.declaredPeriods(in: [plugin]) == [decoy, quarter])
        precondition(Store.declaredPeriods(for: "North", in: plugin) == [quarter, decoy])
        precondition(store.color(channelID: "north", periodID: "custom", label: "月") == .secondary)
        let hidden = plugin.channels.removeLast()
        precondition(Store.declaredPeriods(for: hidden.id, in: plugin).isEmpty)
        try store.setGlobalColor(jade, periodID: "custom")
        plugin.channels.append(hidden)
        let reopened = Store(fileURL: url)
        precondition(reopened.color(channelID: hidden.id, periodID: "quarter", label: "季") == jade.color)
        precondition(reopened.color(channelID: "north", periodID: "quarter", label: "季") == plum.color)
        try store.resetGlobalColor(periodID: "custom")
        let before = try fm.attributesOfItem(atPath: url.path)
        let parent = try fm.attributesOfItem(atPath: url.deletingLastPathComponent().path)
        precondition(before[.posixPermissions] as? Int == 0o600 && parent[.posixPermissions] as? Int == 0o700)
        try store.setChannelColor(jade, channelID: "North", periodID: "quarter")
        let after = try fm.attributesOfItem(atPath: url.path)
        precondition(before[.systemFileNumber] as? Int == after[.systemFileNumber] as? Int)
        let child = Process()
        child.executableURL = Bundle.main.executableURL
        child.arguments = ["--read-colors", url.path]
        try child.run()
        child.waitUntilExit()
        precondition(child.terminationStatus == 0)
        try store.resetChannelColor(channelID: "North", periodID: "quarter")
        precondition(store.customColor(channelID: "North", key: "quarter") == plum)
        try store.setChannelColor(jade, channelID: "North", periodID: "day")
        try store.resetGlobalColor(periodID: "quarter")
        precondition(store.customColor(channelID: "North", key: "quarter") == nil)
        try store.resetChannel("North")
        precondition(!store.hasAnyCustomization)
        try store.resetAll()
        precondition(!fm.fileExists(atPath: url.path))

        let mixed = ##"{"version":1,"periods":{"day":"#bc247a","week":"#FFFFFF00","5h":"#-12345"},"channels":{"North":{"day":false,"quarter":"#008a65"}}}"##
        try Data(mixed.utf8).write(to: url)
        let recovered = Store(fileURL: url)
        precondition(recovered.customColor(channelID: "North", key: "day") == plum)
        precondition(recovered.customColor(channelID: nil, key: "week") == nil)
        precondition(recovered.customColor(channelID: nil, key: "5h") == nil)
        try recovered.setGlobalColor(jade, periodID: "week")
        let saved = try String(contentsOf: url, encoding: .utf8)
        precondition(saved.contains("#BC247A") && saved.contains("North") && !saved.contains("false"))
        for raw in ["{", "[]", "{}", #"{"version":true}"#, #"{"version":1.0}"#, #"{"version":2}"#,
                    #"{"version":1,"periods":[]}"#, String(repeating: " ", count: 65536) + #"{"version":1}"#] {
            try Data(raw.utf8).write(to: url)
            let bad = Store(fileURL: url)
            precondition(bad.isDamaged && !bad.hasAnyCustomization)
            do { try bad.setGlobalColor(jade, periodID: "day"); fatalError("overwrote damaged data") } catch {}
            let bytes = try Data(contentsOf: url)
            precondition(bytes == Data(raw.utf8))
            try bad.resetAll()
            precondition(!bad.isDamaged && !fm.fileExists(atPath: url.path))
        }
        try fm.createDirectory(at: url, withIntermediateDirectories: false)
        precondition(Store(fileURL: url).isDamaged)
        do { try recovered.resetChannel("North"); fatalError("write should fail") } catch {}
        precondition(recovered.customColor(channelID: "North", key: "quarter") == jade)
    }

    static func settings(_ dir: URL) async throws {
        let daemon = dir.appendingPathComponent("daemon-config.json")
        let broken = Data("{".utf8)
        try broken.write(to: daemon)
        let model = DaemonSettingsModel(store: DaemonConfigStore(fileURL: daemon), snapshotURL: nil)
        let channels: [Meta.Channel] = (0..<16).map { index in
            let periods = (0..<8).map { n in Meta.Period(id: "p\(index * 8 + n)", label: "P\(n)") }
            return Meta.Channel(id: "c\(index)", name: "同名", periods: periods, icon: "")
        }
        let provider = Meta(id: "fixture", displayName: "样例", channelIDs: channels.map(\.id),
                            defaultLane: "fast", defaultTimeout: 10, defaultRetries: 0, detected: true,
                            channels: channels)
        model.reload(registry: [provider])
        precondition(model.loadError != nil && Store.declaredPeriods(in: model.providers).count == 128)
        let colors = Store(fileURL: dir.appendingPathComponent("ui.json"))
        let folder = dir.appendingPathComponent("ChannelIcons")
        let icons = ChannelIconStore(directory: folder)
        let view = DaemonSettingsView(model: model, icons: icons, periodColors: colors, onBack: {}, onLayoutChange: {})
            .padding(.horizontal, 12).padding(.vertical, 10).frame(width: 356)
            .background(Color(nsColor: .windowBackgroundColor))
            .environment(\.accessibilityEnabled, true)
        let host = NSHostingView(rootView: view)
        let panel = NSPanel(contentRect: .zero, styleMask: [.borderless, .nonactivatingPanel],
                            backing: .buffered, defer: false)
        panel.contentView = host
        defer { panel.contentView = nil }
        panel.setContentSize(host.fittingSize)
        panel.setFrameOrigin(CGPoint(x: -10000, y: -10000))
        panel.orderFrontRegardless()
        defer { panel.orderOut(nil) }
        try await Task.sleep(for: .milliseconds(150))
        host.layoutSubtreeIfNeeded()
        func wells(_ view: NSView) -> [NSColorWell] {
            if let well = view as? NSColorWell { return [well] }
            return view.subviews.flatMap(wells)
        }
        guard let last = wells(host).first(where: { $0.accessibilityLabel() == "全局 p127" }) else {
            print("missing final global color control"); exit(1)
        }
        last.scrollToVisible(last.bounds)
        try await Task.sleep(for: .milliseconds(80))
        precondition(!last.visibleRect.isEmpty && last.isEnabled)
        precondition(host.fittingSize.height <= 640 && host.fittingSize.width == 356)
        func choose(_ well: NSColorWell, _ rgb: PeriodRGB) {
            precondition(well.colorWellStyle == .minimal && !well.supportsAlpha && well.isContinuous)
            well.color = NSColor(rgb.color)
            precondition(well.sendAction(well.action, to: well.target))
        }
        func press(_ label: String) async throws {
            host.layoutSubtreeIfNeeded()
            let item = (host.accessibilityChildren() ?? []).map { $0 as AnyObject }.first {
                $0.accessibilityLabel?() == label
            }
            precondition(item?.accessibilityPerformPress?() == true)
            try await Task.sleep(for: .milliseconds(100))
            panel.setContentSize(host.fittingSize)
            host.layoutSubtreeIfNeeded()
        }
        func click(_ well: NSColorWell, x: CGFloat = 62, dy: CGFloat = 0) async throws {
            // Reset is at the trailing edge of the same 70pt cell as this 21pt well.
            host.layoutSubtreeIfNeeded()
            let point = well.convert(CGPoint(x: x, y: well.bounds.midY + dy), to: nil)
            precondition(host.bounds.contains(point))
            for type in [NSEvent.EventType.leftMouseDown, .leftMouseUp] {
                let event = NSEvent.mouseEvent(with: type, location: point, modifierFlags: [],
                    timestamp: ProcessInfo.processInfo.systemUptime, windowNumber: panel.windowNumber,
                    context: nil, eventNumber: 1, clickCount: 1, pressure: type == .leftMouseDown ? 1 : 0)!
                NSApp.sendEvent(event)
            }
            try await Task.sleep(for: .milliseconds(100))
        }
        choose(last, jade)
        try await Task.sleep(for: .milliseconds(100))
        precondition(colors.customColor(channelID: nil, key: "p127") == jade)
        try await click(last)
        precondition(!colors.hasAnyCustomization)
        try await press("按渠道单独覆盖")
        let first = wells(host).first { $0.accessibilityLabel() == "c0 p0" }!
        let second = wells(host).first { $0.accessibilityLabel() == "c0 p1" }!
        choose(first, jade)
        choose(second, plum)
        try await Task.sleep(for: .milliseconds(100))
        precondition(colors.overrides("c0") == ["p0": jade, "p1": plum] && colors.overrides("c1").isEmpty)
        try await click(first)
        precondition(colors.overrides("c0") == ["p1": plum])
        precondition(host.fittingSize.height <= 640)
        // Channel reset sits in the header immediately above this row.
        try await click(first, x: 290, dy: first.isFlipped ? -24 : 24)
        precondition(!colors.hasAnyCustomization)
        let shared = NSColorPanel.shared
        shared.setFrameOrigin(panel.frame.origin)
        first.activate(true)
        second.activate(false)
        precondition(!first.isActive && second.isActive)
        shared.color = NSColor(jade.color)
        try await Task.sleep(for: .milliseconds(100))
        precondition(colors.overrides("c0") == ["p1": jade])
        last.activate(true)
        try await press("按渠道单独覆盖")
        precondition(last.isActive && !second.isActive)
        try await press("全部还原")
        precondition(!colors.hasAnyCustomization)
        panel.contentView = nil
        try await Task.sleep(for: .milliseconds(100))
        precondition(!last.isActive && !shared.isVisible)
        let bytes = try Data(contentsOf: daemon)
        precondition(bytes == broken)
        try FileManager.default.removeItem(at: daemon)
        model.reload(registry: Meta.builtInDefaults)
        panel.contentView = host
        try colors.setGlobalColor(jade, periodID: "week")
        try colors.setGlobalColor(jade, periodID: "day")
        try colors.setGlobalColor(PeriodRGB(hex: "#8964DA")!, periodID: "month")
        try colors.setChannelColor(plum, channelID: "codex", periodID: "week")
        try await Task.sleep(for: .milliseconds(100))
        try await press("按渠道单独覆盖")
        for (mode, name) in [(NSAppearance.Name.aqua, "light"), (.darkAqua, "dark")] {
            panel.appearance = NSAppearance(named: mode)
            panel.setContentSize(host.fittingSize)
            try await Task.sleep(for: .milliseconds(120))
            host.layoutSubtreeIfNeeded()
            precondition(host.fittingSize.width == 356 && host.fittingSize.height <= 640)
            precondition(wells(host).contains { $0.accessibilityLabel() == "codex week" })
            if let path = ProcessInfo.processInfo.environment["HUD_TEST_PREVIEW"] {
                let image = host.bitmapImageRepForCachingDisplay(in: host.bounds)!
                host.cacheDisplay(in: host.bounds, to: image)
                try image.representation(using: .png, properties: [:])!.write(to:
                    URL(fileURLWithPath: path + "palette-" + name + ".png"))
            }
        }
        func capture(_ tag: String) async throws {
            for (mode, name) in [(NSAppearance.Name.aqua, "light"), (.darkAqua, "dark")] {
                panel.appearance = NSAppearance(named: mode)
                try await Task.sleep(for: .milliseconds(120))
                panel.setContentSize(host.fittingSize)
                host.layoutSubtreeIfNeeded()
                precondition(host.fittingSize.width == 356 && host.fittingSize.height <= 640)
                if let path = ProcessInfo.processInfo.environment["HUD_TEST_PREVIEW"] {
                    let image = host.bitmapImageRepForCachingDisplay(in: host.bounds)!
                    host.cacheDisplay(in: host.bounds, to: image)
                    try image.representation(using: .png, properties: [:])!.write(to:
                        URL(fileURLWithPath: path + tag + "-" + name + ".png"))
                }
            }
        }
        func visibleLabels() -> [String] {
            let nodes = (host.accessibilityChildren() ?? []).map { $0 as AnyObject }
            return nodes.compactMap { $0.accessibilityLabel?() }
                + nodes.compactMap { $0.accessibilityValue?() as String? }
        }
        func subset(_ count: Int) -> Meta {
            Meta(id: "fixture", displayName: "样例", channelIDs: channels.prefix(count).map(\.id),
                 defaultLane: "fast", defaultTimeout: 10, defaultRetries: 0, detected: true,
                 channels: Array(channels.prefix(count)))
        }
        model.reload(registry: [subset(2)])
        try colors.setChannelColor(jade, channelID: "c0", periodID: "obsolete")
        try colors.setChannelColor(plum, channelID: "c1", periodID: "p8")
        try await capture("overflow")
        precondition(visibleLabels().contains("可滚动"))
        precondition(PeriodColorSettings.summary(model.providers, colors) == "已改 1/2")
        model.reload(registry: [subset(1)])
        try await capture("fits")
        precondition(!visibleLabels().contains("可滚动"))
        precondition(PeriodColorSettings.summary(model.providers, colors) == "已改 0/1")
        try await press("按渠道单独覆盖")
        model.reload(registry: [subset(2)] + Meta.builtInDefaults)
        try await capture("plugin-settings")
        precondition(visibleLabels().contains("选择 c0 图标") && visibleLabels().contains("选择 c1 图标"))
        model.addLane()
        try await capture("plugin-edit")
        model.reload(registry: Meta.builtInDefaults)
        let sample = dir.appendingPathComponent("sample.png")
        let rect = NSRect(x: 0, y: 0, width: 16, height: 16)
        let image = host.bitmapImageRepForCachingDisplay(in: rect)!
        host.cacheDisplay(in: rect, to: image)
        try image.representation(using: .png, properties: [:])!.write(to: sample)
        try icons.replace("offline", with: sample)
        func iconFiles() throws -> [URL:Data] {
            let files = try FileManager.default.contentsOfDirectory(at: folder, includingPropertiesForKeys: nil)
            return try Dictionary(uniqueKeysWithValues: files.map { ($0, try Data(contentsOf: $0)) })
        }
        let originalIcons = try iconFiles()
        let originalColors = try Data(contentsOf: dir.appendingPathComponent("ui.json"))
        model.addLane()
        model.renameText = "每小时"
        precondition(model.commitRename())
        let target = model.pollingLanes[2].id
        model.setMinutes(target, 60)
        model.setLane("kimi", to: target)
        model.requestDeletion("slow")
        model.destination = target
        try await capture("reassign")
        precondition(visibleLabels().contains("确认删除"))
        try await press("确认删除")
        precondition(model.lane(for: "antigravity") == target)
        for _ in 3...16 { model.addLane() }
        try await capture("scroll")
        func fields(_ view: NSView) -> [NSTextField] {
            if let field = view as? NSTextField, field.isEditable { return [field] }
            return view.subviews.flatMap(fields)
        }
        precondition(fields(host).contains { $0.stringValue == "通道 16" && !$0.visibleRect.isEmpty })
        precondition(!FileManager.default.fileExists(atPath: daemon.path))
        precondition(model.save())
        let after = try Data(contentsOf: dir.appendingPathComponent("ui.json"))
        let savedIcons = try iconFiles()
        precondition(originalColors == after && savedIcons == originalIcons)
        print("Settings: 2x8 overflow, 1x8 fit, reassignment, lane 16 visible, colors and icons unchanged")
    }
}
