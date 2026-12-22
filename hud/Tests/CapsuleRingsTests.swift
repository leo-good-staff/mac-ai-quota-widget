import AppKit
import SwiftUI

private final class CapsuleBridge: URLProtocol {
    override class func canInit(with request: URLRequest) -> Bool { true }
    override class func canonicalRequest(for request: URLRequest) -> URLRequest { request }
    override func startLoading() {
        let url = request.url!
        let response = HTTPURLResponse(url: url, statusCode: url.path == "/v1/pools" ? 404 : 200,
                                       httpVersion: nil, headerFields: nil)!
        client?.urlProtocol(self, didReceive: response, cacheStoragePolicy: .notAllowed)
        client?.urlProtocol(self, didLoad: Data(#"{"watchdog":{"state":"healthy"}}"#.utf8))
        client?.urlProtocolDidFinishLoading(self)
    }
    override func stopLoading() {}
}

@main @MainActor
struct CapsuleRingsTests {
    static var checks = 0
    static var failures = 0
    static func check(_ ok: Bool, _ message: String) {
        checks += 1
        if !ok { print("FAIL: \(message)"); failures += 1 }
    }

    static func modelTests() {
        func gauge(_ value: Double?, _ reset: String? = nil, _ style: ResetStyle = .muted) -> GaugeDatum {
            GaugeDatum(period: "月", remaining: value, resetText: reset, resetStyle: style)
        }
        func card(_ id: String, _ gauges: [GaugeDatum] = [], stale: Bool = false) -> ChannelQuota {
            ChannelQuota(id: id, name: id, gauges: gauges, subText: nil, detailTooltip: nil, isStale: stale)
        }
        func rings(_ channels: [ChannelQuota], layout: OverviewLayout = OverviewLayout(),
                   ao: AOSnapshot? = nil, online: Bool = true, v2: Bool? = true) -> [CapsuleRing] {
            let widget = WidgetSnapshot(generatedAt: nil, channels: channels, autoRefreshEnabled: v2)
            return CapsuleRing.project(widget: widget, layout: layout, ao: ao, aoOnline: online)
        }

        let red = Color(red: 0.96, green: 0.38, blue: 0.34)
        let orange = Color(red: 0.95, green: 0.65, blue: 0.15)
        let green = Color(red: 0.20, green: 0.80, blue: 0.45)
        let samples: [(Double?, Color, String)] = [
            (nil, .secondary, "--"), (-1, .secondary, "--"), (101, .secondary, "--"),
            (0, .secondary, "0%"), (0.001, red, "<0.1%"), (0.2, red, "0.2%"),
            (5.5, red, "5.5%"), (19.6, red, "19.6%"), (19.999, red, "<20%"),
            (20, orange, "20%"), (28, orange, "28%"), (49.9, orange, "49.9%"),
            (49.999, orange, "<50%"), (50, green, "50%"), (100, green, "100%")
        ]
        for (value, color, text) in samples {
            let reading = QuotaDisplay(value)
            check(reading.color == color, "quota color \(String(describing: value))")
            check((reading.percent ?? "--") == text, "quota label \(text)")
        }
        check([0, 0.001, 19.999, 20, 49.999, 50, 100].map { QuotaDisplay($0).capsuleTextColor } ==
              [.primary, HUDPalette.capsuleRed, HUDPalette.capsuleRed, HUDPalette.capsuleOrange,
               HUDPalette.capsuleOrange, HUDPalette.capsuleGreen, HUDPalette.capsuleGreen],
              "caption warnings keep unrounded thresholds")
        check(QuotaColors.watchdogColor("healthy", online: true) == green &&
              QuotaColors.watchdogColor("failed", online: true) == red, "health is independent of quota")
        for value in [Double.nan, .infinity, -.infinity, -1, 101] {
            let reading = QuotaDisplay(value)
            check(reading.isUnknown && reading.fraction == 0 && reading.percent == nil && reading.color == .secondary,
                  "invalid value is unknown")
        }
        check(!QuotaDisplay(0).isUnknown && QuotaDisplay(0).fraction == 0 && QuotaDisplay(nil).isUnknown, "zero vs missing")
        check(QuotaDisplay(0.2).fraction == 0.002 && QuotaDisplay(100).fraction == 1, "no artificial minimum arc")
        check(QuotaColors.alertColor(ChannelAlert(badge: "错误", detail: "", isError: true)) == red &&
              QuotaColors.alertColor(ChannelAlert(badge: "超时", detail: "", isError: false)) == orange,
              "alerts keep their colors at zero")
        let ids = ["codex", "agy-claude", "agy-gemini", "kimi", "workbuddy", "minimax", "alibabatokenplan"]
        let marks = ids.map { CapsuleMark(channelID: $0) }
        check(marks.allSatisfy { $0 != .other }, "all installed plugin marks")
        for bad in ["file:///tmp", "https://invalid", "M 0 0;C 4", "M 0 0;L nan 3", "M 0 0;L 17 3"] {
            check(CapsuleMark(channelID: "north", icon: bad) == .other, "malformed icon")
        }
        check(CapsuleMark(channelID: "new-channel") == .other, "unknown channel fallback")
        let box = CGRect(x: 0, y: 0, width: 16, height: 16)
        var paths: [Path] = []
        for mark in marks + [.other] {
            let path = mark.path(in: box)
            check(!paths.contains(path) && !path.isEmpty && box.contains(path.boundingRect), "distinct bounded mark \(mark)")
            let inner = (CapsuleLayout.diameter / 2 - CapsuleLayout.line - 1) * 16 / CapsuleLayout.icon
            let clear = (0..<360).allSatisfy { degree in
                let angle = Double(degree) * .pi / 180
                return !path.contains(CGPoint(x: 8 + cos(angle) * inner, y: 8 + sin(angle) * inner), eoFill: true)
            }
            check(clear, "mark clears the inside of the arc \(mark)")
            paths.append(path)
        }

        var dated = gauge(40, "12-31", .normal)
        dated.resetAt = Calendar.current.date(from: DateComponents(year: 2030, month: 12, day: 31, hour: 23, minute: 57))
        let a = card("a", [gauge(82), gauge(0.5, "满额"), dated])
        let b = card("b", [gauge(0)])
        let c = card("ao-bridge", [gauge(.nan), gauge(.infinity), gauge(-1, " — ", .normal), gauge(101, " ", .hourly)])
        let raw = rings([a, b, c, card(" "), card("b", [gauge(56)])])
        check(raw.compactMap(\.id) == ["a", "b", "ao-bridge"], "channel IDs distinct from plugin, blank/duplicate removed")
        guard raw.count == 3 else { return }
        check(raw.map(\.remaining) == [0.5, 0, nil], "finite minimum, first duplicate, invalid values")
        check(raw[0].help.contains("0.5%") && raw[0].help.contains("12-31 23:57 重置") && !raw[0].help.contains("满额"),
              "precision and meaningful resets")
        check(raw[0].resetTime == nil && rings([card("none", [gauge(25, "12-31", .normal)])])[0].help == "none · 25%\n月 25%",
              "no non-limiting or date-only fallback")
        var unknown = gauge(nil)
        unknown.resetAt = dated.resetAt
        check(rings([card("unknown", [unknown])])[0].resetTime == nil, "no outer reset without a value")
        check(!raw[2].help.contains("重置") && raw[2].help.contains("未知"), "invalid resets and values")
        func period(_ title: String, _ value: Double?) -> GaugeDatum {
            GaugeDatum(period: title, remaining: value, resetText: nil, resetStyle: .muted)
        }
        let tied = card("tie", [period("月", nil), period("5h", 28), period("日", 28), period("周", 80)])
        let selected = rings([tied])[0]
        check(selected.title == "5h" && selected.remaining == 28 && selected.help.contains("日 28%"),
              "first valid minimum wins a tie even without an hourly reset, all periods remain in help")
        func layers(_ gauges: [GaugeDatum]) -> [String] {
            rings([card("test", gauges)])[0].layers.map(\.title)
        }
        check(selected.layers.map(\.title) == ["月", "周", "5h"] && selected.layers.first?.remaining == nil,
              "keep unknown monthly track, week and first minimum without changing help")
        check(layers([period("5h", 0), period("周", 40)]) == ["周", "5h"] &&
              layers([period("5h", 99), period("周", 2)]) == ["周", "5h"], "missing month, stable order")
        check(layers([period("周", 90), period("月", 10)]) == ["月", "周"] &&
              layers([period("1h", 20), period("日", 40), period("12h", 30)]) == ["日", "12h", "1h"],
              "legacy long to short")
        check(layers([period("5h", 100), period("周", 10), period("日", 0), period("月", 2)]) == ["月", "周", "日"],
              "prioritize limiting day over non-limiting short window")
        let custom = GaugeDatum(period: "月", remaining: 0, resetText: nil, resetStyle: .normal, periodID: "custom")
        let monthly = GaugeDatum(period: "M", remaining: 55, resetText: nil, resetStyle: .normal, periodID: "month")
        let plugin = rings([card("plugin", [period("周", 60), custom, monthly, period("日", 12)])])[0]
        check(plugin.layers.map(\.title) == ["M", "月", "周"] && plugin.title == "月" && plugin.help.contains("日 12%"),
              "IDs override captions, preserve custom position and all hover rows")
        check(plugin.layers.first?.color == HUDPalette.capsuleMonth && plugin.layers[1].color == .secondary,
              "custom ID does not inherit monthly color")
        let semantic: [(String, String?, Color)] = [
            ("M", "month", HUDPalette.capsuleMonth), ("W", "week", HUDPalette.capsuleWeek),
            ("D", "day", HUDPalette.capsuleDay), ("S", "5h", HUDPalette.capsuleHours),
            ("月", "custom", .secondary), ("月", nil, HUDPalette.capsuleMonth),
            ("周", nil, HUDPalette.capsuleWeek), ("日", nil, HUDPalette.capsuleDay),
            ("5h", nil, HUDPalette.capsuleHours), ("12h", nil, HUDPalette.capsuleHours),
            ("季", nil, .secondary)
        ]
        for (title, id, expected) in semantic {
            let gauge = GaugeDatum(period: title, remaining: 74, resetText: nil, resetStyle: .normal, periodID: id)
            let layer = rings([card("sem-\(id ?? title)", [gauge])])[0].layers
            check(layer.count == 1 && layer[0].color == expected, "single ring period color \(title)/\(id ?? "legacy")")
        }
        check([74.0, 35.0, 10.0, 0.6, 0.0].map { QuotaDisplay($0).capsuleTextColor } ==
              [HUDPalette.capsuleGreen, HUDPalette.capsuleOrange, HUDPalette.capsuleRed, HUDPalette.capsuleRed, .primary],
              "capsule percentage caption keeps quota warning colors")
        check(raw[1].layers.count == 1 && raw[1].layers.first?.remaining == 0 &&
              rings([card("empty")])[0].layers.isEmpty, "zero vs absent gauge")
        let precise = card("exact", [period("月", 28.2), period("周", 28.1)])
        check(rings([precise])[0].title == "周", "select before rounding")
        check(raw[2].title == nil && raw[1].title == "月", "no period for unknown, retain zero period")
        check(rings([card("legacy", [period("剩", 18)])])[0].title == "—", "no guessed cycle")
        check(rings([card("short", [period("1h", 0.2)])])[0].title == "1h", "legacy short periods retain title")
        let first = UUID(), second = UUID()
        let layout = OverviewLayout(order: [.ao, .channel("ao-bridge"), .channel("b"), .channel("a")],
                                    groups: [.init(id: first, name: "A"), .init(id: UUID(), name: "空"),
                                             .init(id: second, name: "B")],
                                    membership: [.channel("a"): first, .channel("b"): first, .ao: second])
        check(rings([a, b, c], layout: layout).compactMap(\.id) == ["b", "a", "ao-bridge"], "groups, then ungrouped")
        check(rings([a, c], layout: layout).compactMap(\.id) == ["a", "ao-bridge"], "missing channel")
        check(rings([c, b, a], layout: layout).compactMap(\.id) == ["b", "a", "ao-bridge"], "reappearing channel")
        let bridge = AOSnapshotParser.parse([
            "provider_resets": ["kimi_monthly": "2030-03-15T08:00:00Z"],
            "provider_credits": ["bailian": ["remaining": 123, "total": 500]],
            "rotation": ["candidates": [["provider": "agy-gemini", "quota_pct": 44, "quota_state": "measured"]]],
            "channels": [["identity_id": "workbuddy_chrome", "last_action_state": "failed", "last_error_class": "auth"]]
        ])
        let channels = [card("kimi", [gauge(10, "—")]), card("agy-gemini", [gauge(nil)]),
                        card("alibabatokenplan"), card("workbuddy")]
        let legacy = rings(channels, ao: bridge, v2: nil)
        check(legacy.count == 4, "legacy channel count")
        guard legacy.count == 4 else { return }
        check(legacy[0].help.contains("重置") && legacy[1].help.contains("周 44%") && legacy[2].help.contains("123/"),
              "legacy Kimi, AGY and credits")
        check(rings(channels, ao: bridge, online: false, v2: nil)[1].remaining == nil, "no offline AGY fallback")
        let v2 = rings(channels, ao: bridge, v2: false)
        check(v2.count == 4, "v2 channel count")
        guard v2.count == 4 else { return }
        check(!v2[0].help.contains("重置") && v2[1].remaining == nil && !v2[2].help.contains("123/"), "v2 authoritative")
        check(v2[3].alert?.badge == "需重登" && legacy[3].alert?.badge == "需重登", "WorkBuddy login takes priority")
        var stale = card("s", [gauge(21)], stale: true)
        stale.alert = ChannelAlert(badge: "超时", detail: "稍后再试", isError: false)
        var failed = card("f", [gauge(nil)], stale: true)
        failed.alert = ChannelAlert(badge: "异常", detail: "登录失效", isError: true)
        let six = (1...6).map { card("d\($0)") }
        guard let more = rings(six + [stale, failed]).last, let mixed = rings(six + [c, failed]).last else {
            check(false, "missing overflow")
            return
        }
        check(more.overflow == 2 && more.title == nil && more.remaining == 21 && more.isStale && more.alert?.isError == true,
              "folded severity and stale minimum")
        check(more.help.contains("超时") && more.help.contains("异常") && more.help.contains("数据已过期"), "folded warnings")
        check(mixed.remaining == nil && !mixed.isStale, "unknown, partly stale overflow")
        let many = card("many", [gauge(nil), gauge(5.5), gauge(28), gauge(100)])
        check(rings([many]).first?.remaining == 5.5 && rings(six + [many, b]).last?.remaining == 0,
              "minimum valid reading across periods and overflow")
        check(rings([many]).first?.channels.first?.periods.map { QuotaDisplay($0.remaining).color }
              == [.secondary, red, orange, green], "periods retain independent colors")
    }

    static func resetTests() {
        let original = NSTimeZone.default
        defer { NSTimeZone.default = original }
        NSTimeZone.default = TimeZone(secondsFromGMT: 8 * 3600)!
        let midnight = "2030-12-31T16:00:00.000Z"
        func sample(_ date: Any, second: Double = 17) -> CapsuleRing {
            let root: [String: Any] = [
                "provider_registry": [["id": "orbit", "channel_ids": ["north"], "channels": [
                    ["id": "north", "name": "北星", "periods": [
                        ["id": "quarter", "label": "季"], ["id": "5h", "label": "5h"]]]]]],
                "channels": [["id": "north", "detected": true, "provider": "orbit", "gauges": [
                    ["period": "5h", "remaining_pct": second, "resets_at": "2031-01-01T02:07:20+09:00"],
                    ["period": "季", "remaining_pct": 17, "resets_at": date]]]]
            ]
            let widget = QuotaSnapshotV2Parser.parse(root, now: ParserUtil.parseISO(midnight)!)
            return CapsuleRing.project(widget: widget, layout: OverviewLayout(), ao: nil, aoOnline: false)[0]
        }
        let tied = sample(midnight)
        check(tied.resetTime == "00:00" && sample(midnight, second: 16).resetTime == "01:07",
              "outer time belongs to the limiting period, first wins ties")
        check(tied.title == "季" && tied.help == "北星 · 17%\n季 17% · 01-01 00:00 重置\n5h 17% · 01-01 01:07 重置",
              "local year boundary, real midnight, plugin tie in declaration order, short reset exactly once")
        check(tied != sample("2030-12-31T16:01:00Z"), "minute-only change invalidates a stationary hover")
        for bad: Any in [NSNull(), 0, "1970-01-01T00:00:00Z", "2030-12-31", "invalid",
                         "2030-02-30T00:00:00Z", "2030-12-31T16:00:00Zjunk"] as [Any] {
            let invalid = sample(bad)
            check(invalid.resetTime == nil && invalid.help == "北星 · 17%\n季 17%\n5h 17% · 01-01 01:07 重置",
                  "invalid first reset never borrows another period: \(bad)")
        }
        let legacy = WidgetSnapshotParser.parse(["entries": [["provider": "codex",
            "secondary": ["resetsAt": midnight, "usedPercent": 22, "windowMinutes": 10080],
            "usageRows": [["id": "weekly", "percentLeft": 18, "window": ["resetsAt": "1970-01-01T00:00:00Z"]]]]]])
        let old = CapsuleRing.project(widget: legacy, layout: OverviewLayout(), ao: nil, aoOnline: false)
        check(old.first?.help.contains("周 18% · 01-01 00:00 重置") == true, "legacy valid window fallback")
        NSTimeZone.default = TimeZone(secondsFromGMT: -7 * 3600)!
        check(sample(midnight).help.contains("季 17% · 12-31 09:00 重置"), "same instant in a western zone")
    }

    struct EmptyAccounts: TOTPAccountStoring {
        func list() async throws -> [SavedTOTPAccountSummary] { [] }
        func load(id: UUID) async throws -> SavedTOTPAccount? { nil }
        func save(_ account: SavedTOTPAccount) async throws { fatalError() }
        func delete(id: UUID) async throws { fatalError() }
    }

    // Render an unclipped ChannelIcon in the same appearance and backing material
    // as the mounted capsule, then compare the entire square, including corners.
    static func checkIcons(_ ids: [String], side: CGFloat, opening: CGFloat, icons: ChannelIconStore,
                           plugin: String, panel: NSPanel, slots: [CGRect], suffix: String) throws {
        guard slots.count == ids.count, let host = panel.contentView else {
            check(false, "missing icon slots"); return
        }
        let sample = HStack(spacing: 0) {
            ForEach(ids, id: \.self) { id in
                ChannelIcon(channelID: id, icons: icons, defaultIcon: id == "plugin" ? plugin : nil)
                    .frame(width: side, height: side)
                    .frame(width: 40, height: 32)
            }
        }.background { ZStack { VisualEffectBackground(); HUDPalette.backingTint } }
        let reference = NSHostingView(rootView: sample)
        let window = NSPanel(contentRect: .zero, styleMask: [.borderless, .nonactivatingPanel],
                             backing: .buffered, defer: false)
        window.appearance = panel.appearance
        window.contentView = reference
        defer { window.contentView = nil }
        window.setContentSize(reference.fittingSize)
        reference.layoutSubtreeIfNeeded()
        func bitmap(_ view: NSView) -> NSBitmapImageRep {
            let rep = view.bitmapImageRepForCachingDisplay(in: view.bounds)!
            view.cacheDisplay(in: view.bounds, to: rep)
            return rep
        }
        let actual = bitmap(host), full = bitmap(reference)
        if let path = ProcessInfo.processInfo.environment["HUD_TEST_PREVIEW"] {
            try full.representation(using: .png, properties: [:])!.write(to:
                URL(fileURLWithPath: path + "uncut-" + suffix + ".png"))
        }
        let scale = actual.pixelsWide / 368
        let half = Int(side / 2) * scale
        check(side * sqrt(2) < opening, "all four corners clear the innermost track \(suffix)")
        for (index, slot) in slots.enumerated() {
            let center = Int(slot.midX - panel.frame.minX) * scale
            var differences = 0
            for y in -half..<half {
                for x in -half..<half {
                    let a = actual.colorAt(x: center + x, y: 18 * scale + y)!.usingColorSpace(.sRGB)!
                    let b = full.colorAt(x: (index * 40 + 20) * scale + x, y: 16 * scale + y)!.usingColorSpace(.sRGB)!
                    if max(abs(a.redComponent - b.redComponent), abs(a.greenComponent - b.greenComponent),
                           abs(a.blueComponent - b.blueComponent)) > 0.03 { differences += 1 }
                }
            }
            check(differences == 0, "\(ids[index]) \(suffix) differs from uncut icon at \(differences) pixels")
        }
    }

    static func renderTests() async throws {
        for period in ["月", "周", "日", "5h", "24h", "—"] {
            for value in ["<0.1%", "49.9%", "<100%", "100%"] {
                let renderer = ImageRenderer(content: CapsuleCaption(title: period, percent: value))
                renderer.proposedSize = ProposedViewSize(width: 38, height: nil)
                let size = renderer.nsImage?.size ?? .zero
                check(size.width > 0 && size.width <= 38 && size.height > 0 && size.height <= 14,
                      "untruncated caption \(period) \(value) fits label row \(size)")
            }
        }
        let dir = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        try FileManager.default.createDirectory(at: dir, withIntermediateDirectories: true)
        defer { try? FileManager.default.removeItem(at: dir) }
        let suite = "test.capsule.\(UUID())"
        let defaults = UserDefaults(suiteName: suite)!
        defer { defaults.removePersistentDomain(forName: suite) }
        defaults.set(Data("bad".utf8), forKey: OverviewStore.key)
        check(OverviewSession(defaults: defaults).savedLayout == OverviewLayout(), "protected layout falls back")
        let layout = OverviewLayout(order: [.channel("b"), .channel("c"), .channel("a")])
        check(OverviewStore(defaults: defaults).write(layout), "temporary layout")
        defaults.set(true, forKey: "aiqh.collapsed")
        let state = HUDState(defaults: defaults)
        let url = dir.appendingPathComponent("quota.json")
        let config = URLSessionConfiguration.ephemeral
        config.protocolClasses = [CapsuleBridge.self]
        let loader = DataLoader(quotaURL: url, manualSnapshotURL: dir.appendingPathComponent("manual.json"),
                                aoURL: URL(string: "http://fixture.invalid/v1/snapshot")!,
                                pacingConfigURL: dir.appendingPathComponent("pacing.json"),
                                injectedSession: URLSession(configuration: config))
        defer { loader.stop() }
        state.observeOverview(loader)
        let icons = ChannelIconStore(directory: dir.appendingPathComponent("icons"))
        let colors = PeriodColorStore(fileURL: dir.appendingPathComponent("colors.json"))
        let root = HUDRootView(loader: loader, state: state,
            toolboxModel: ToolboxModel(store: ToolboxStore(fileURL: dir.appendingPathComponent("tools.json"))),
            totpModel: TOTPModel(store: EmptyAccounts()),
            daemonSettingsModel: DaemonSettingsModel(
                store: DaemonConfigStore(fileURL: dir.appendingPathComponent("daemon.json")), snapshotURL: nil), icons: icons, periodColors: colors)
        let size = CGSize(width: 368, height: 52)
        check(CapsuleLayout.hitHeight >= 42 && CapsuleLayout.slot >= 40 &&
              CapsuleLayout.diameter == 32 && CapsuleLayout.line == 2 && CapsuleLayout.icon == 16,
              "reserve room for a one-line quota caption in every hit target without resizing icons")
        check(HUDWindowLayout.collapsedSize == size, "window size matches capsule")
        let safe = CGRect(x: -1440, y: 100, width: 1440, height: 840)
        var position = HUDWindowPosition()
        position.top = CGPoint(x: -50, y: 115)
        check(position.frame(size: HUDWindowLayout.collapsedSize, safe: safe) ==
              CGRect(x: -376, y: 104, width: 368, height: 52), "capsule fits bottom right")
        position.top = CGPoint(x: -690, y: 880)
        position.persist(CGRect(x: -690, y: 836, width: 304, height: 44), defaults: defaults)
        let restored = HUDWindowPosition(defaults: defaults).frame(size: size, safe: safe)
        check(restored.minX == -690 && restored.maxY == 880, "old 44pt capsule keeps its top edge after relaunch")
        let before = position.frame(size: size, safe: safe)
        let expanded = position.frame(size: CGSize(width: 526, height: 344), safe: safe)
        check(before.maxY == expanded.maxY && before.minX == expanded.minX &&
              position.frame(size: size, safe: safe) == before, "preserve top anchor on round trip")
        let panel = HUDPanel(contentRect: CGRect(origin: CGPoint(x: -10000, y: -10000), size: size),
                             styleMask: [.borderless, .nonactivatingPanel], backing: .buffered, defer: false)
        let host = DraggableHostingView(rootView: root.environment(\.accessibilityEnabled, true))
        let prior = panel.allowsToolTipsWhenApplicationIsInactive
        let priorMoved = panel.acceptsMouseMovedEvents
        panel.level = NSWindow.Level(rawValue: Int(CGWindowLevelForKey(.desktopIconWindow)) + 1)
        panel.isMovableByWindowBackground = true
        panel.becomesKeyOnlyIfNeeded = true
        panel.contentView = host
        // Like AppMain, use a saved anchor, independent of AppKit's automatic content resizing.
        var anchor = CGPoint(x: panel.frame.minX, y: panel.frame.maxY)
        state.onLayoutChange = { [weak panel, weak host] in
            DispatchQueue.main.async {
                guard let panel, let host else { return }
                let target = host.fittingSize
                panel.setFrame(CGRect(x: anchor.x, y: anchor.y - target.height,
                                      width: target.width, height: target.height), display: true)
            }
        }
        OverviewInput(session: state.overview, viewport: state.viewport).attach(to: panel)
        defer { panel.contentView = nil }

        func nodes() -> [AnyObject] {
            host.layoutSubtreeIfNeeded()
            return (host.accessibilityChildren() ?? []).map { $0 as AnyObject }
        }
        func tipSlots(_ view: NSView) -> [NSView] {
            (view.toolTip == nil ? [] : [view]) + view.subviews.flatMap(tipSlots)
        }
        func row(_ id: String, _ pct: Double?, _ status: String = "ok", period: String = "周") -> [String: Any] {
            let gauges: [[String: Any]] = pct.map { [["period": period, "remaining_pct": $0]] } ?? []
            return ["id": id, "detected": true, "gauges": gauges, "status": status]
        }
        func render(_ rows: [[String: Any]], _ name: String, timed: Bool = false, paused: Bool = false, registry: [[String: Any]] = []) async throws -> [String] {
            anchor = CGPoint(x: panel.frame.minX, y: panel.frame.maxY)
            var snapshot: [String: Any] = ["schema_version": 2, "channels": rows, "auto_refresh": ["enabled": !paused]]
            if !registry.isEmpty { snapshot["provider_registry"] = registry }
            let data = try JSONSerialization.data(withJSONObject: snapshot)
            let expected = QuotaSnapshotV2Parser.parse(snapshot)
            try data.write(to: url)
            loader.refresh()
            for _ in 0..<100 where loader.widget != expected || loader.ao == nil {
                try await Task.sleep(for: .milliseconds(20))
            }
            try await Task.sleep(for: .milliseconds(80))
            let ax = nodes()
            check(loader.widget == expected && loader.aoAvailable, "fixture \(name)")
            let target = CGSize(width: 368, height: timed ? 60 : 52)
            check(host.fittingSize == target && panel.frame.size == target &&
                  anchor == CGPoint(x: panel.frame.minX, y: panel.frame.maxY), "size and anchor \(name) \(panel.frame)")
            check(panel.allowsToolTipsWhenApplicationIsInactive == prior && !panel.isKeyWindow && !NSApp.isActive,
                  "unchanged window help policy, no activation \(name)")
            let items = ax.filter { $0.accessibilityFrame?().height == (timed ? 56 : 48) }
            check(items.count == min(7, rows.count), "slots \(name)")
            var widths = Array(repeating: CGFloat(40), count: min(7, rows.count))
            if rows.count > 7 { widths[6] = 44 }
            check(items.compactMap { $0.accessibilityFrame?().width } == widths, "slot widths \(name)")
            check(items.allSatisfy { $0.accessibilityHelp?() == $0.accessibilityLabel?() }, "same AX and help \(name)")
            check(ax.first?.accessibilityFrame?().width == 6 && ax.last?.accessibilityFrame?().width == 16,
                  "watchdog and arrow \(name)")
            check(tipSlots(host).isEmpty, "no native slot tooltips \(name)")
            if let path = ProcessInfo.processInfo.environment["HUD_TEST_PREVIEW"],
               let image = host.bitmapImageRepForCachingDisplay(in: host.bounds) {
                host.cacheDisplay(in: host.bounds, to: image)
                try image.representation(using: .png, properties: [:])?.write(to: URL(fileURLWithPath: path + name + ".png"))
            }
            return items.compactMap { $0.accessibilityLabel?() }
        }
        check(nodes().contains { $0.accessibilityValue?() as String? == "加载中…" } &&
              !nodes().contains { $0.accessibilityFrame?().width == 6 }, "loading without invented values or watchdog")
        _ = try await render([], "zero")
        check(nodes().contains { $0.accessibilityValue?() as String? == "暂无渠道" }, "empty")
        let one = try await render([row("a", 0.5)], "one")
        check(one.first?.contains("0.5%") == true, "small positive")
        let reset = ISO8601DateFormatter().string(from: Date().addingTimeInterval(3600))
        let multi: [String: Any] = ["id": "b", "detected": true, "gauges": [
            ["period": "周", "remaining_pct": 80], ["period": "5h", "remaining_pct": 22, "resets_at": reset]]]
        let rows = [row("a", 0), multi, row("c", nil)]
        let labels = try await render(rows, "three", timed: true)
        check(labels.map { String($0.prefix(1)) } == ["b", "c", "a"], "saved order and per-channel rings")
        check(labels.first?.contains("周 80%") == true && labels.first?.contains("5h 22%") == true &&
              labels.first?.contains("重置") == true, "periods with reset")
        check(labels.contains { $0.hasPrefix("c") && $0.contains("未知") } &&
              labels.contains { $0.hasPrefix("a") && $0.contains("0%") }, "unknown and zero")

        // Sample just clockwise from 12 o'clock. Each arc must have a neutral gap
        // before the next one, even when the limiting reading is the middle ring.
        let triple: [String: Any] = ["id": "codex", "detected": true, "gauges": [
            ["period": "5h", "remaining_pct": 100],
            ["period": "周", "remaining_pct": 28],
            ["period": "月", "remaining_pct": 72]]]
        let pair: [String: Any] = ["id": "agy-claude", "detected": true, "gauges": [
            ["period": "5h", "remaining_pct": 12],
            ["period": "周", "remaining_pct": 85]]]
        let cycles = [triple, pair, row("agy-gemini", 100, period: "日"),
                      row("kimi", 0, period: "月"), row("workbuddy", nil),
                      row("minimax", 0.2, period: "5h"), row("alibabatokenplan", 43, "auth_required")]
        for (mode, suffix) in [(NSAppearance.Name.aqua, "light"), (.darkAqua, "dark")] {
            panel.appearance = NSAppearance(named: mode)
            _ = try await render(cycles, "cycles-" + suffix)
            let image = host.bitmapImageRepForCachingDisplay(in: host.bounds)!
            host.cacheDisplay(in: host.bounds, to: image)
            let scale = CGFloat(image.pixelsWide) / host.bounds.width
            let slots = nodes().compactMap { $0.accessibilityFrame?() }.filter { $0.width == 40 }
            guard slots.count == 7 else { check(false, "seven cycle samples"); return }
            let tinyX = Int((slots[5].midX - panel.frame.minX) * scale)
            let tip = image.colorAt(x: tinyX, y: Int(3 * scale))?.usingColorSpace(.sRGB)
            check((tip?.saturationComponent ?? 0) > 0.15, "visible 0.2% tip at noon \(suffix)")
            for (slot, expected) in zip(slots, [3, 2, 1, 0, 0]) {
                let x = Int((slot.midX - panel.frame.minX + 2) * scale)
                var bands = 0, colored = false
                for y in 0..<Int(14 * scale) {
                    let color = image.colorAt(x: x, y: y)?.usingColorSpace(.sRGB)
                    let next = (color?.saturationComponent ?? 0) > 0.15
                    if next && !colored { bands += 1 }
                    colored = next
                }
                check(bands == expected, "separate arcs \(suffix): expected \(expected), got \(bands)")
            }
        }
        let native = ["codex", "agy-claude", "agy-gemini", "kimi", "workbuddy", "minimax", "alibabatokenplan"]
        let plugin = "M 0 0;L 16 0;L 16 16;L 0 16;Z;M 4 4;L 12 4;L 12 12;L 4 12;Z"
        let periods = [["id": "month", "label": "月"], ["id": "week", "label": "周"], ["id": "5h", "label": "5h"]]
        let detail: [String: Any] = ["id": "plugin", "name": "插件", "icon": plugin, "periods": periods]
        let square = dir.appendingPathComponent("square.png")
        let tile = ImageRenderer(content: Color.cyan.frame(width: 32, height: 32))
        try NSBitmapImageRep(cgImage: tile.cgImage!).representation(using: .png, properties: [:])!.write(to: square)
        try icons.replace("square", with: square)
        for (mode, suffix) in [(NSAppearance.Name.aqua, "light"), (.darkAqua, "dark")] {
            panel.appearance = NSAppearance(named: mode)
            for ids in [native, ["square", "plugin"]] {
                for count in 1...3 {
                    let name = (ids == native ? "native" : "custom") + "-\(count)-" + suffix
                    let rows = ids.map { id in
                        var item = triple
                        item["id"] = id
                        item["gauges"] = Array((triple["gauges"] as! [[String: Any]]).prefix(count))
                        return item
                    }
                    let labels = try await render(rows, name, registry: [["id": "plugin", "channels": [detail]]])
                    check(labels.map { String($0.prefix { $0 != " " }) } == ids.map { $0 == "plugin" ? "插件" : $0 },
                          "matched icon order \(name)")
                    let slots = nodes().compactMap { $0.accessibilityFrame?() }.filter { $0.width == 40 }
                    try checkIcons(ids, side: [16, 14, 10][count - 1], opening: [28, 22, 16][count - 1],
                                   icons: icons, plugin: plugin, panel: panel, slots: slots, suffix: name)
                }
            }
        }
        func resolveSwatches(_ colors: [Color], appearance: NSAppearance?) -> [NSColor] {
            let view = NSHostingView(rootView: HStack(spacing: 0) {
                ForEach(colors.indices, id: \.self) { i in colors[i].frame(width: 12, height: 12) }
            })
            let w = NSPanel(contentRect: .zero, styleMask: [.borderless, .nonactivatingPanel],
                            backing: .buffered, defer: false)
            w.appearance = appearance
            w.contentView = view
            defer { w.contentView = nil }
            w.setContentSize(CGSize(width: CGFloat(colors.count * 12), height: 12))
            view.layoutSubtreeIfNeeded()
            let rep = view.bitmapImageRepForCachingDisplay(in: view.bounds)!
            view.cacheDisplay(in: view.bounds, to: rep)
            let s = CGFloat(rep.pixelsWide) / view.bounds.width
            return colors.indices.map { i in
                pixel(rep, CGPoint(x: CGFloat(i * 12 + 6), y: 6), scale: s)
            }
        }
        func rgbDistance(_ a: NSColor, _ b: NSColor) -> CGFloat {
            max(abs(a.redComponent - b.redComponent),
                abs(a.greenComponent - b.greenComponent),
                abs(a.blueComponent - b.blueComponent))
        }
        func pixel(_ image: NSBitmapImageRep, _ point: CGPoint, scale: CGFloat) -> NSColor {
            image.colorAt(x: Int(round(point.x * scale)), y: Int(round(point.y * scale)))?.usingColorSpace(.sRGB) ?? .black
        }
        func ringPixel(_ image: NSBitmapImageRep, slot: CGRect, layer: Int, angleDeg: CGFloat = 10, scale: CGFloat) -> NSColor {
            let cx = slot.midX - panel.frame.minX
            let cy: CGFloat = 18
            let radius = CapsuleLayout.diameter / 2 - CapsuleLayout.line / 2 - CGFloat(layer) * CapsuleLayout.pitch
            let rad = angleDeg * .pi / 180
            return pixel(image, CGPoint(x: cx + sin(rad) * radius, y: cy - cos(rad) * radius), scale: scale)
        }
        func arcLumaRange(_ image: NSBitmapImageRep, slot: CGRect, scale: CGFloat) -> CGFloat {
            let cx = slot.midX - panel.frame.minX
            let cy: CGFloat = 18
            let lumas = stride(from: 180.0, through: 300.0, by: 2.0).map { degree -> CGFloat in
                let rad = degree * .pi / 180
                let c = pixel(image, CGPoint(x: cx + cos(rad) * 15, y: cy + sin(rad) * 15), scale: scale)
                return 0.2126 * c.redComponent + 0.7152 * c.greenComponent + 0.0722 * c.blueComponent
            }
            return (lumas.max() ?? 0) - (lumas.min() ?? 0)
        }
        func slotByPrefix(_ prefix: String, height: CGFloat) -> CGRect? {
            nodes().first {
                guard let f = $0.accessibilityFrame?(), f.width == 40, f.height == height else { return false }
                return ($0.accessibilityLabel?() ?? "").hasPrefix(prefix)
            }?.accessibilityFrame?()
        }
        let weekRegistry: [[String: Any]] = [[
            "id": "synth",
            "channel_ids": ["north", "south", "east"],
            "channels": [
                ["id": "north", "name": "北星", "icon": plugin, "periods": [
                    ["id": "week", "label": "W"]]],
                ["id": "south", "name": "南星", "icon": plugin, "periods": [
                    ["id": "month", "label": "M"]]],
                ["id": "east", "name": "东星", "icon": plugin, "periods": [
                    ["id": "custom", "label": "月"]]]
            ]
        ]]
        func makeTimed(_ rows: [[String: Any]], timed: Bool) -> [[String: Any]] {
            guard timed else { return rows }
            let reset = ISO8601DateFormatter().string(from: Date().addingTimeInterval(3600))
            return rows.map { item in
                var copy = item
                guard var gauges = copy["gauges"] as? [[String: Any]], !gauges.isEmpty,
                      gauges[0]["remaining_pct"] as? Double != nil else { return copy }
                gauges[0]["resets_at"] = reset
                copy["gauges"] = gauges
                return copy
            }
        }
        let weekRows: [[String: Any]] = [
            row("codex", 74, period: "周"),
            row("agy-claude", 35, period: "周"),
            row("agy-gemini", 10, period: "周"),
            ["id": "north", "detected": true, "provider": "synth", "gauges": [["period": "W", "remaining_pct": 74]]],
            ["id": "kimi", "detected": true, "gauges": [["period": "5h", "remaining_pct": 84], ["period": "周", "remaining_pct": 70]]],
            ["id": "minimax", "detected": true, "gauges": [["period": "5h", "remaining_pct": 84], ["period": "周", "remaining_pct": 70], ["period": "月", "remaining_pct": 60]]],
            row("alibabatokenplan", 0, "auth_required", period: "周")
        ]
        let semanticsRows: [[String: Any]] = [
            row("workbuddy", 0.6, period: "月"),
            ["id": "south", "detected": true, "provider": "synth", "gauges": [["period": "M", "remaining_pct": 74]]],
            ["id": "north", "detected": true, "provider": "synth", "gauges": [["period": "W", "remaining_pct": 74]]],
            row("agy-gemini", 74, period: "日"),
            row("minimax", 74, period: "5h"),
            ["id": "east", "detected": true, "provider": "synth", "gauges": [["period": "月", "remaining_pct": 74]]],
            row("kimi", nil)
        ]
        for (mode, suffix) in [(NSAppearance.Name.aqua, "light"), (.darkAqua, "dark")] {
            panel.appearance = NSAppearance(named: mode)
            let swatches = resolveSwatches([HUDPalette.capsuleMonth, HUDPalette.capsuleWeek, HUDPalette.capsuleDay,
                                            HUDPalette.capsuleHours, QuotaColors.green, QuotaColors.orange, QuotaColors.red],
                                           appearance: panel.appearance)
            let (monthC, weekC, dayC, hoursC) = (swatches[0], swatches[1], swatches[2], swatches[3])
            let baseline = mode == .aqua ? [0x7031AD, 0x1255AB, 0x006A75, 0xA02E76]
                                           : [0xD5ADFF, 0x83BDFF, 0x60E4E9, 0xFFA9D9]
            // The shipped defaults use NSColor(red:...), unlike user-supplied sRGB hex.
            let referenceColors = baseline.map { rgb in
                Color(nsColor: NSColor(red: CGFloat(rgb >> 16) / 255, green: CGFloat(rgb >> 8 & 255) / 255,
                                       blue: CGFloat(rgb & 255) / 255, alpha: 1))
            }
            let expected = resolveSwatches(referenceColors, appearance: panel.appearance)
            for (actual, original) in zip(swatches, expected) {
                check(rgbDistance(actual, original) < 0.04, "baseline period color \(suffix)")
            }
            let (greenC, orangeC, redC) = (swatches[4], swatches[5], swatches[6])
            for timed in [false, true] {
                let tag = "\(suffix)-\(timed ? 60 : 52)"
                _ = try await render(makeTimed(weekRows, timed: timed), "ring-week-\(tag)", timed: timed, registry: weekRegistry)
                let weekImg = host.bitmapImageRepForCachingDisplay(in: host.bounds)!
                host.cacheDisplay(in: host.bounds, to: weekImg)
                let scale = CGFloat(weekImg.pixelsWide) / host.bounds.width
                let h: CGFloat = timed ? 56 : 48
                guard let w74 = slotByPrefix("codex ", height: h),
                      let w35 = slotByPrefix("agy-claude ", height: h),
                      let w10 = slotByPrefix("agy-gemini ", height: h),
                      let wID = slotByPrefix("北星 ", height: h),
                      let wDouble = slotByPrefix("kimi ", height: h),
                      let wTriple = slotByPrefix("minimax ", height: h),
                      let wZero = slotByPrefix("alibabatokenplan ", height: h) else {
                    check(false, "seven week color slots \(tag)"); continue
                }
                let s74 = ringPixel(weekImg, slot: w74, layer: 0, scale: scale)
                let s35 = ringPixel(weekImg, slot: w35, layer: 0, scale: scale)
                let s10 = ringPixel(weekImg, slot: w10, layer: 0, scale: scale)
                let sID = ringPixel(weekImg, slot: wID, layer: 0, scale: scale)
                let dWeek = ringPixel(weekImg, slot: wDouble, layer: 0, scale: scale)
                let dHours = ringPixel(weekImg, slot: wDouble, layer: 1, scale: scale)
                let tMonth = ringPixel(weekImg, slot: wTriple, layer: 0, scale: scale)
                let tWeek = ringPixel(weekImg, slot: wTriple, layer: 1, scale: scale)
                let tHours = ringPixel(weekImg, slot: wTriple, layer: 2, scale: scale)
                for (label, c) in [("single74", s74), ("single35", s35), ("single10", s10),
                                    ("idWeek74", sID), ("doubleWeek", dWeek), ("tripleWeek", tWeek)] {
                    check(rgbDistance(c, weekC) < 0.04, "\(tag) \(label) matches capsuleWeek: got \(c) expected \(weekC)")
                }
                check(rgbDistance(s74, s35) < 0.03 && rgbDistance(s74, s10) < 0.03 &&
                      rgbDistance(s74, sID) < 0.03 && rgbDistance(s74, dWeek) < 0.03 &&
                      rgbDistance(s74, tWeek) < 0.03, "\(tag) week ring identical across pcts and 1/2/3 rings")
                check(rgbDistance(dHours, hoursC) < 0.04 && rgbDistance(tHours, hoursC) < 0.04 &&
                      rgbDistance(tMonth, monthC) < 0.04, "\(tag) multi-ring month/5h retain palette")
                let zeroArc = ringPixel(weekImg, slot: wZero, layer: 0, scale: scale)
                check(zeroArc.saturationComponent < 0.12, "\(tag) 0% stays gray track: sat=\(zeroArc.saturationComponent)")
                let dot = pixel(weekImg, CGPoint(x: wZero.midX - panel.frame.minX + 14, y: 4), scale: scale)
                check(rgbDistance(dot, redC) < 0.06, "\(tag) error dot stays red at 0%: got \(dot) expected \(redC)")
                let zeroDashRange = arcLumaRange(weekImg, slot: wZero, scale: scale)

                _ = try await render(makeTimed(semanticsRows, timed: timed), "ring-sem-\(tag)", timed: timed, registry: weekRegistry)
                let semImg = host.bitmapImageRepForCachingDisplay(in: host.bounds)!
                host.cacheDisplay(in: host.bounds, to: semImg)
                guard let sMonthTiny = slotByPrefix("workbuddy ", height: h),
                      let sIDMonth = slotByPrefix("南星 ", height: h),
                      let sIDWeek = slotByPrefix("北星 ", height: h),
                      let sDay = slotByPrefix("agy-gemini ", height: h),
                      let sHours = slotByPrefix("minimax ", height: h),
                      let sCustom = slotByPrefix("东星 ", height: h),
                      let sUnknown = slotByPrefix("kimi ", height: h) else {
                    check(false, "seven semantic color slots \(tag)"); continue
                }
                let tinyMonth = ringPixel(semImg, slot: sMonthTiny, layer: 0, angleDeg: 0, scale: scale)
                let idMonth = ringPixel(semImg, slot: sIDMonth, layer: 0, scale: scale)
                let idWeek = ringPixel(semImg, slot: sIDWeek, layer: 0, scale: scale)
                let legDay = ringPixel(semImg, slot: sDay, layer: 0, scale: scale)
                let legHours = ringPixel(semImg, slot: sHours, layer: 0, scale: scale)
                let custom = ringPixel(semImg, slot: sCustom, layer: 0, scale: scale)
                check(rgbDistance(tinyMonth, monthC) < 0.06 && rgbDistance(tinyMonth, redC) > 0.15,
                      "\(tag) single 0.6% month is purple not red: got \(tinyMonth)")
                check(rgbDistance(idMonth, monthC) < 0.04 && rgbDistance(idMonth, greenC) > 0.15,
                      "\(tag) single id=month is purple not green: got \(idMonth)")
                check(rgbDistance(idWeek, weekC) < 0.04 && rgbDistance(idWeek, greenC) > 0.15,
                      "\(tag) single id=week is blue not green: got \(idWeek)")
                check(rgbDistance(legDay, dayC) < 0.04 && rgbDistance(legDay, greenC) > 0.15,
                      "\(tag) single legacy day is teal not green: got \(legDay)")
                check(rgbDistance(legHours, hoursC) < 0.04 && rgbDistance(legHours, orangeC) > 0.15 && rgbDistance(legHours, greenC) > 0.15,
                      "\(tag) single legacy 5h is rose not green: got \(legHours)")
                check(custom.saturationComponent < 0.12, "\(tag) single custom disguised label stays neutral: sat=\(custom.saturationComponent)")
                let unknownArc = ringPixel(semImg, slot: sUnknown, layer: 0, scale: scale)
                let unknownDashRange = arcLumaRange(semImg, slot: sUnknown, scale: scale)
                check(unknownArc.saturationComponent < 0.12 && unknownDashRange > zeroDashRange + 0.05,
                      "\(tag) unknown track stays gray dashed vs 0% solid: zero=\(zeroDashRange) unknown=\(unknownDashRange)")
            }
        }
        let reference = [row("codex", 28), row("agy-claude", 100, period: "5h"),
                         row("agy-gemini", 5.5, period: "日"), row("kimi", 0, period: "月"),
                         row("workbuddy", 0.2), row("minimax", 0, period: "5h"), row("alibabatokenplan", 0, period: "月")]
        let brands = [row("codex", 88), row("agy-claude", 46), row("agy-gemini", 69),
                      row("kimi", 12), row("workbuddy", nil), row("minimax", 56, "stale"),
                      row("alibabatokenplan", 0, "auth_required")]
        for (mode, suffix) in [(NSAppearance.Name.aqua, "light"), (.darkAqua, "dark")] {
            panel.appearance = NSAppearance(named: mode)
            _ = try await render(reference, "quota-" + suffix)
            guard let widget = loader.widget else { throw CocoaError(.fileReadUnknown) }
            let projected = CapsuleRing.project(widget: widget, layout: layout, ao: nil, aoOnline: false)
            check(projected.compactMap(\.remaining) == [28, 100, 5.5, 0, 0.2, 0, 0], "reference order and amounts")
            check(projected.map(\.title) == ["周", "5h", "日", "月", "周", "5h", "月"], "periods follow screenshot order")
            let long = [0.001, 19.6, 19.999, 49.9, 99.6, 99.999, 100.0].enumerated().map {
                row("wide-\($0.offset)", $0.element, period: "5h")
            }
            _ = try await render(long, "wide-" + suffix)
            let boundary = [row("codex", nil), row("agy-claude", 0, "auth_required"), row("agy-gemini", 0.2),
                            row("kimi", 19.999), row("workbuddy", 20), row("minimax", 49.999), row("alibabatokenplan", 50)]
            _ = try await render(boundary, "thresholds-" + suffix)
            let multiPeriod = ChannelQuota(id: "multi", name: "多周期", gauges:
                zip(["周", "月", "5h"], [5.5, 28, 100]).map {
                    GaugeDatum(period: $0.0, remaining: $0.1, resetText: nil, resetStyle: .muted)
                }, subText: nil, detailTooltip: nil, isStale: false)
            let multiRing = CapsuleRing.project(widget: WidgetSnapshot(generatedAt: nil, channels: [multiPeriod]),
                                                layout: layout, ao: nil, aoOnline: false).first
            let sample = VStack(spacing: 10) {
                HStack(spacing: 8) {
                    ForEach([nil, 0, 0.2, 5.5, 28, 100] as [Double?], id: \.self) { value in
                        GaugeView(remaining: value, period: "周")
                    }
                }
                HStack {
                    ProviderCard(channel: multiPeriod)
                    AOCard(loader: loader)
                }
                .frame(width: 332)
                CapsuleCard(ring: multiRing)
            }
            .padding(10)
            .background(mode == .aqua ? Color(white: 0.98) : Color(white: 0.12))
            .environment(\.colorScheme, mode == .aqua ? .light : .dark)
            .environment(\.accessibilityEnabled, true)
            let view = NSHostingView(rootView: sample)
            let window = NSPanel(contentRect: .zero, styleMask: [.borderless, .nonactivatingPanel],
                                 backing: .buffered, defer: false)
            window.appearance = panel.appearance
            window.contentView = view
            defer { window.contentView = nil }
            window.setContentSize(view.fittingSize)
            try await Task.sleep(for: .milliseconds(50))
            view.layoutSubtreeIfNeeded()
            let texts = (view.accessibilityChildren() ?? []).compactMap { child -> String? in
                let node = child as AnyObject
                guard let label = node.accessibilityValue?() as String? else { return nil }
                return label
            }
            check(!window.isVisible && loader.aoOnline && loader.ao?.watchdogState == "healthy"
                  && texts.filter { $0 == "--" }.count >= 2 && !texts.contains("OK"),
                  "healthy watchdog cannot fill an unknown gauge")
            if let path = ProcessInfo.processInfo.environment["HUD_TEST_PREVIEW"],
               let image = view.bitmapImageRepForCachingDisplay(in: view.bounds) {
                view.cacheDisplay(in: view.bounds, to: image)
                try image.representation(using: .png, properties: [:])?.write(to:
                    URL(fileURLWithPath: path + "gauges-" + suffix + ".png"))
            }
            let result = try await render(brands, "brands-" + suffix)
            check(result.count == 7 && result[4].contains("未知") && result[5].contains("数据已过期")
                  && result[6].contains("0%"), "brand states " + suffix)
            _ = try await render(brands + [row("other", 20)], "brands-more-" + suffix)
            let before = try await render(reference, "original-" + suffix)
            let widgetBefore = loader.widget
            let layoutBefore = defaults.data(forKey: OverviewStore.key)
            for (id, color) in [("agy-claude", NSColor.systemBlue), ("agy-gemini", .systemPink)] {
                let url = dir.appendingPathComponent(id + ".png")
                let context = CGContext(data: nil, width: 80, height: 80, bitsPerComponent: 8, bytesPerRow: 0,
                                        space: CGColorSpaceCreateDeviceRGB(),
                                        bitmapInfo: CGImageAlphaInfo.premultipliedLast.rawValue)!
                context.setFillColor(color.cgColor)
                context.fillEllipse(in: CGRect(x: 4, y: 4, width: 72, height: 72))
                context.setFillColor(NSColor.white.cgColor)
                context.fill(CGRect(x: 20, y: 35, width: 40, height: 10))
                if id == "agy-gemini" { context.fill(CGRect(x: 35, y: 20, width: 10, height: 40)) }
                let rep = NSBitmapImageRep(cgImage: context.makeImage()!)
                try rep.representation(using: .png, properties: [:])!.write(to: url)
                try icons.replace(id, with: url)
            }
            try await Task.sleep(for: .milliseconds(80))
            let after = nodes().filter { $0.accessibilityFrame?().height == 48 }
            check(before == after.compactMap { $0.accessibilityLabel?() } && widgetBefore == loader.widget &&
                  layoutBefore == defaults.data(forKey: OverviewStore.key), "icons preserve channels, status and layout")
            let bitmap = host.bitmapImageRepForCachingDisplay(in: host.bounds)!
            host.cacheDisplay(in: host.bounds, to: bitmap)
            let scale = CGFloat(bitmap.pixelsWide) / size.width
            func iconPixel(_ index: Int) -> NSColor {
                guard let frame = after[index].accessibilityFrame?() else { return .black }
                let x = Int((frame.midX - panel.frame.minX - 5) * scale)
                guard (0..<bitmap.pixelsWide).contains(x) else { return .black }
                return bitmap.colorAt(x: x, y: Int(19 * scale))?.usingColorSpace(.sRGB) ?? .black
            }
            if let path = ProcessInfo.processInfo.environment["HUD_TEST_PREVIEW"] {
                try bitmap.representation(using: .png, properties: [:])!.write(to:
                    URL(fileURLWithPath: path + "custom-" + suffix + ".png"))
            }
            check(after.count == 7 && iconPixel(1).blueComponent > 0.8 && iconPixel(1).redComponent < 0.4 &&
                  iconPixel(2).redComponent > 0.8 && iconPixel(2).greenComponent < 0.5, "both live icons \(suffix)")
            try icons.reset("agy-claude")
            try icons.reset("agy-gemini")
        }
        panel.appearance = nil
        let saved = defaults.data(forKey: OverviewStore.key)
        state.overview.begin()
        state.overview.reset()
        check(state.overview.layout != state.overview.savedLayout, "draft differs")
        panel.level = .floating
        let changed = try await render([rows[0], row("b", 91, "auth_required"), rows[2]], "updated")
        check(changed.first == "b · 91%\n周 91%\n需重登 · 登录已失效，请重新连接账号", "same ID value and alert, draft ignored")
        let recovered = try await render([rows[0], row("b", 91), rows[2]], "recovered")
        check(recovered.first == "b · 91%\n周 91%", "same ID cleared alert without value change")
        state.overview.cancel()
        let seven = rows + [row("d", 85), row("e", 53, "stale"), row("f", 0.5), row("g", 66, "timeout")]
        let all = try await render(seven, "seven", timed: true)
        check(all.count == 7 && all[4].contains("数据已过期") && all[6].contains("刷新超时"), "stale and warning")
        let eight = seven + [row("h", 16)]
        let two = try await render(eight, "eight", timed: true)
        check(two.last == "g · 66% · 刷新超时\nh · 16%", "6 plus two")
        let nine = try await render(eight + (1...7).map { row("more\($0)", 73) }, "fifteen", timed: true)
        check(nine.last?.split(separator: "\n").count == 9 && nine.last?.contains("more7 · 73%") == true, "all nine")
        _ = try await render(eight, "two-again", timed: true)
        let back = try await render(Array(seven.reversed()), "back", timed: true)
        check(back == all, "saved order preserved through reordering and removal")
        let deleted = try await render(seven.filter { $0["id"] as? String != "b" }, "deleted")
        check(deleted.first == "c · 未知", "new owner of first slot")
        check(defaults.data(forKey: OverviewStore.key) == saved, "layout unchanged")
        for (type, flags) in [(NSEvent.EventType.leftMouseDown, NSEvent.ModifierFlags()), (.rightMouseDown, []),
                              (.leftMouseDown, .control)] {
            let event = NSEvent.mouseEvent(with: type, location: CGPoint(x: 39, y: 22), modifierFlags: flags,
                timestamp: 0, windowNumber: panel.windowNumber, context: nil, eventNumber: 1, clickCount: 1, pressure: 1)!
            check(panel.intercept?(event) == false && panel.isMovableByWindowBackground, "drag/menu passthrough")
        }
        guard all.count == 7, two.count == 7, nine.count == 7, labels.count == 3 else {
            check(false, "required mounted slot labels")
            return
        }
        // Exercise only this process's mounted windows. No pointer warps or posted input.
        for origin in [CGPoint(x: -1500, y: -952), CGPoint(x: -504, y: -210)] {
            let owner = CGRect(origin: origin, size: size)
            let bounds = CGRect(x: -1500, y: -952, width: 1300, height: 786)
            let frame = CapsuleCardPanel.placement(size: CGSize(width: 246, height: 110),
                                                 anchor: owner.minX + 39, owner: owner, safe: bounds)
            check(bounds.contains(frame) && !frame.intersects(owner), "safe placement at \(origin)")
        }
        let first = NSScreen.screens.first!.visibleFrame
        let last = NSScreen.screens.last!.visibleFrame
        panel.hidesOnDeactivate = false
        panel.alphaValue = 0
        panel.ignoresMouseEvents = true
        panel.setFrameOrigin(CGPoint(x: first.minX, y: first.maxY - size.height))
        panel.isReleasedWhenClosed = false
        panel.level = NSWindow.Level(rawValue: Int(CGWindowLevelForKey(.desktopIconWindow)) + 1)
        panel.orderFrontRegardless()
        defer { panel.orderOut(nil) }
        try await Task.sleep(for: .milliseconds(40))
        _ = try await render(seven, "mounted", timed: true)
        guard let hover = panel.capsuleHover, let area = hover.trackingAreas.first,
              let owner = area.owner as? NSView else {
            check(false, "mounted tracking area")
            return
        }
        check(panel.acceptsMouseMovedEvents &&
              area.options.contains([.activeAlways, .mouseMoved, .mouseEnteredAndExited, .inVisibleRect]),
              "continuous, inactive tracking")
        check(hover.hitTest(.zero) == nil && hover.bounds.size == CGSize(width: 284, height: 56), "passive tracking size")
        let strip = panel.convertToScreen(hover.convert(hover.bounds, to: nil))
        let frames = nodes().compactMap { $0.accessibilityFrame?() }.filter { $0.height == 56 }
        check(panel.frame.contains(strip) && hover.visibleRect.contains(hover.bounds) && frames.count == 7,
              "tracking area is fully reachable")
        for (index, frame) in frames.enumerated() {
            check(frame == CGRect(x: strip.minX + CGFloat(index * 40), y: strip.minY, width: 40, height: 56),
                  "slot and tracking area coincide at \(index)")
        }
        // Only run refreshNow against a freshly created stand-in in build.sh's temporary HOME.
        let daemon = URL(fileURLWithPath: DataLoader.daemonPath)
        let sandbox = FileManager.default.temporaryDirectory.resolvingSymlinksInPath()
        guard daemon.resolvingSymlinksInPath().path.hasPrefix(sandbox.path + "/") else {
            check(false, "run with a temporary HOME under TMPDIR")
            return
        }
        try FileManager.default.createDirectory(at: daemon.deletingLastPathComponent(), withIntermediateDirectories: true)
        try Data("#!/bin/sh\n/bin/sleep 1\n".utf8).write(to: daemon, options: .withoutOverwriting)
        defer { try? FileManager.default.removeItem(at: daemon) }
        try FileManager.default.setAttributes([.posixPermissions: 0o700], ofItemAtPath: daemon.path)
        var refreshes = 0, expansions = 0
        state.onRefresh = { refreshes += 1; loader.refreshNow() }
        state.onToggleCollapse = { expansions += 1 }
        guard let button = nodes().first(where: { $0.accessibilityLabel?() == "刷新全部渠道" }),
              let refresh = button.accessibilityFrame?(),
              let arrow = nodes().first(where: { $0.accessibilityHelp?() == "展开" })?.accessibilityFrame?() else {
            check(false, "collapsed refresh and expand buttons")
            return
        }
        check(button.accessibilityHelp?() == "真实刷新全部渠道" && refresh.size == CGSize(width: 18, height: 18)
              && strip.maxX < refresh.minX && refresh.maxX < arrow.minX && panel.frame.contains(arrow),
              "refresh fits between overflow and arrow")
        // Local synthetic times with distinct first, last and missing resets.
        func stamp(_ hour: Int, _ minute: Int) -> String {
            let day = DateComponents(year: 2031, month: 1, day: 2, hour: hour, minute: minute)
            return ISO8601DateFormatter().string(from: Calendar(identifier: .gregorian).date(from: day)!)
        }
        var timedRows = reference
        for (i, hour) in [0, 7, 15, 20, 9, 11, 23].enumerated() where i != 4 {
            var gauges = timedRows[i]["gauges"] as! [[String: Any]]
            gauges[0]["resets_at"] = stamp(hour, i * 9)
            timedRows[i]["gauges"] = gauges
        }
        timedRows[0]["name"] = "北星"
        timedRows[0]["gauges"] = [
            ["period": "周", "remaining_pct": 28, "resets_at": stamp(0, 0)],
            ["period": "日", "remaining_pct": 32, "resets_at": stamp(8, 23)],
            ["period": "5h", "remaining_pct": 100]]
        var timedCycles = timedRows
        var withReset = triple["gauges"] as! [[String: Any]]
        withReset[1]["resets_at"] = stamp(0, 0)
        timedCycles[0] = triple
        timedCycles[0]["gauges"] = withReset
        var pairReset = pair["gauges"] as! [[String: Any]]
        pairReset[0]["resets_at"] = stamp(7, 9)
        timedCycles[1] = pair
        timedCycles[1]["gauges"] = pairReset
        timedCycles[4] = cycles[4]
        timedCycles[6] = cycles[6]
        for (mode, suffix) in [(NSAppearance.Name.aqua, "light"), (.darkAqua, "dark")] {
            panel.appearance = NSAppearance(named: mode)
            let labels = try await render(timedCycles, "cycles-times-" + suffix, timed: true)
            check(labels.first?.contains("周 28% · 01-02 00:00 重置") == true &&
                  labels[1].contains("5h 12% · 01-02 07:09 重置"), "middle and inner resets")
        }
        let originalFrame = panel.frame
        let point = panel.convertPoint(fromScreen: CGPoint(x: refresh.midX, y: refresh.midY))
        func click() {
            for type in [NSEvent.EventType.leftMouseDown, .leftMouseUp] {
                NSApp.sendEvent(NSEvent.mouseEvent(with: type, location: point, modifierFlags: [],
                    timestamp: ProcessInfo.processInfo.systemUptime, windowNumber: panel.windowNumber,
                    context: nil, eventNumber: 1, clickCount: 1, pressure: type == .leftMouseDown ? 1 : 0)!)
            }
        }
        for (mode, suffix) in [(NSAppearance.Name.aqua, "light"), (.darkAqua, "dark")] {
            panel.appearance = NSAppearance(named: mode)
            let paused = mode == .darkAqua
            _ = try await render(timedRows, "ready-" + suffix, timed: true, paused: paused)
            let count = refreshes
            click()
            check(refreshes == count + 1 && loader.manualRefreshing, "first inactive click refreshes once")
            _ = try await render(timedRows, "busy-" + suffix, timed: true, paused: paused)
            check(nodes().contains { $0.accessibilityHelp?() == "刷新中…" && $0.accessibilityFrame?() == refresh },
                  "refreshing in place")
            click()
            for _ in 0..<120 where loader.manualRefreshing { try await Task.sleep(for: .milliseconds(20)) }
            check(refreshes == count + 1 && !loader.manualRefreshing && loader.autoRefreshEnabled == !paused &&
                  nodes().contains { $0.accessibilityHelp?() == "真实刷新全部渠道" }, "no repeat, reset, preserve pause")
            check(expansions == 0 && state.collapsed && panel.frame == originalFrame && !panel.isKeyWindow &&
                  !NSApp.isActive, "refresh without expanding, moving or taking focus")
            print("refresh \(suffix) paused=\(paused) calls=\(refreshes - count) expansions=\(expansions) key=\(panel.isKeyWindow) frame=\(panel.frame)")
        }
        panel.appearance = nil
        _ = try await render(seven, "after-refresh", timed: true)
        func event(_ x: CGFloat, _ type: NSEvent.EventType = .mouseMoved,
                   _ flags: NSEvent.ModifierFlags = [], y: CGFloat = 18) -> NSEvent {
            let point = hover.convert(CGPoint(x: x, y: y), to: nil)
            return NSEvent.mouseEvent(with: type, location: point, modifierFlags: flags,
                timestamp: ProcessInfo.processInfo.systemUptime, windowNumber: panel.windowNumber,
                context: nil, eventNumber: 0, clickCount: 1, pressure: 0)!
        }
        func showing() -> CapsuleCardPanel? {
            NSApp.windows.compactMap { $0 as? CapsuleCardPanel }.first(where: \.isVisible)
        }
        func elapsed(_ start: TimeInterval) -> Double { (ProcessInfo.processInfo.systemUptime - start) * 1000 }
        func now() -> TimeInterval { ProcessInfo.processInfo.systemUptime }
        func open(_ x: CGFloat, _ name: String) async throws {
            let start = now()
            owner.mouseEntered(with: event(x))
            while showing() == nil && elapsed(start) < 500 { try await Task.sleep(for: .milliseconds(1)) }
            let delay = elapsed(start)
            print(String(format: "enter %@ %.2f ms", name, delay))
            check(showing() != nil && delay >= 95 && delay < 300, "delayed reveal \(name)")
        }
        try await open(17, "desktop")
        for outside in [event(280), event(17, y: -1), event(17, y: 56), event(-1)] {
            if showing() == nil { try await open(17, "edge") }
            panel.sendEvent(outside)
            check(showing() == nil, "out of ring strip")
        }
        owner.mouseEntered(with: event(17))
        try await Task.sleep(for: .milliseconds(65))
        owner.mouseMoved(with: event(51))
        try await Task.sleep(for: .milliseconds(55))
        check(showing() == nil, "quick pass")
        owner.mouseExited(with: event(-1))
        try await Task.sleep(for: .milliseconds(130))
        check(showing() == nil, "cancelled reveal")
        try await open(17, "re-enter")
        guard let card = showing(), let content = card.contentView as? NSHostingView<CapsuleCard> else {
            check(false, "nonactivating mounted card")
            return
        }
        func matches(_ label: String) -> Bool {
            let current = content.rootView.ring?.help
            let match = showing() === card && current == label && card.level == panel.level &&
                panel.screen?.visibleFrame.contains(card.frame) == true && !card.frame.intersects(panel.frame) &&
                card.frame.width > 150 && card.frame.height >= 30
            if !match {
                print("card visible=\(showing() === card) frame=\(card.frame) content=\(current ?? "nil") expected=\(label)")
            }
            return match
        }
        func capture(_ name: String) throws {
            guard let path = ProcessInfo.processInfo.environment["HUD_TEST_PREVIEW"] else { return }
            content.layoutSubtreeIfNeeded()
            guard let rep = content.bitmapImageRepForCachingDisplay(in: content.bounds) else {
                check(false, "bitmap \(name)")
                return
            }
            content.cacheDisplay(in: content.bounds, to: rep)
            try rep.representation(using: .png, properties: [:])?.write(to: URL(fileURLWithPath: path + name + ".png"))
        }
        print("mounted: \(panel.frame) area \(hover.bounds) card \(card.frame) level \(card.level)")
        check(matches(all[0]) && card.frame.maxY < panel.frame.minY, "initial content below top edge")
        check(card.ignoresMouseEvents && !card.canBecomeKey && !card.canBecomeMain && !card.isKeyWindow &&
              !panel.isKeyWindow && !NSApp.isActive, "nonactivating passive card")
        try capture("periods")
        // Exercise the label row in window coordinates, including the first/last glyphs.
        let labelY: CGFloat = hover.isFlipped ? 39 : 17
        for x: CGFloat in [1, 39, 40, 240, 279] {
            panel.sendEvent(event(x, y: labelY))
            check(matches(all[Int(x / 40)]), "caption target at x=\(x)")
        }
        panel.sendEvent(event(51))
        check(matches(all[1]), "window mouse move switches")
        owner.mouseMoved(with: event(17))
        for index in [1, 2, 3, 4, 5, 6, 5, 4, 3, 2, 1, 0] {
            let start = now()
            panel.sendEvent(event(CGFloat(index * 40 + 20)))
            let delay = elapsed(start)
            print(String(format: "switch %d %.2f ms", index, delay))
            check(matches(all[index]) && delay < 80, "immediate switch \(index)")
            if index == 4 { try capture("stale") }
        }
        // A mounted card must update without pointer motion, a new snapshot or a new panel.
        let jade = PeriodRGB(hex: "#008A65")!
        let plum = PeriodRGB(hex: "#BC247A")!
        func bitmap(_ view: NSView) -> NSBitmapImageRep {
            view.layoutSubtreeIfNeeded()
            let image = view.bitmapImageRepForCachingDisplay(in: view.bounds)!
            view.cacheDisplay(in: view.bounds, to: image)
            return image
        }
        func containsInk(_ image: NSBitmapImageRep, width: CGFloat, rect: CGRect, ink: NSColor) -> Bool {
            let scale = CGFloat(image.pixelsWide) / width
            for x in Int(rect.minX * scale)..<Int(rect.maxX * scale) {
                for y in Int(rect.minY * scale)..<Int(rect.maxY * scale) {
                    if let c = image.colorAt(x: x, y: y)?.usingColorSpace(.sRGB), rgbDistance(c, ink) < 0.04 {
                        return true
                    }
                }
            }
            return false
        }
        for (mode, suffix) in [(NSAppearance.Name.aqua, "light"), (.darkAqua, "dark")] {
            panel.appearance = NSAppearance(named: mode)
            card.appearance = panel.appearance
            let inks = resolveSwatches([jade.color, plum.color], appearance: panel.appearance)
            for timed in [false, true] {
                let tag = "\(suffix)-\(timed ? 60 : 52)"
                let labels = try await render(timed ? timedCycles : cycles, "baseline-" + tag, timed: timed)
                panel.sendEvent(event(17))
                try await Task.sleep(for: .milliseconds(80))
                let original = bitmap(content)
                let data = try Data(contentsOf: url)
                let layoutBytes = defaults.data(forKey: OverviewStore.key)
                let titleArea = CGRect(x: 10, y: 32, width: 20, height: content.bounds.height - 33)
                func verifyTitle(_ ink: NSColor, _ stage: String) async throws {
                    try await Task.sleep(for: .milliseconds(90))
                    check(matches(labels[0]) && containsInk(bitmap(content), width: content.bounds.width,
                          rect: titleArea, ink: ink), "stationary hover \(stage) \(tag)")
                }
                try colors.setGlobalColor(jade, periodID: "week")
                try await verifyTitle(inks[0], "global")
                try colors.setChannelColor(plum, channelID: "codex", periodID: "week")
                try colors.setGlobalColor(jade, periodID: "day")
                try colors.setGlobalColor(PeriodRGB(hex: "#8964DA")!, periodID: "month")
                try await verifyTitle(inks[1], "override")
                let sample = bitmap(host)
                let scale = CGFloat(sample.pixelsWide) / host.bounds.width
                let slots = nodes().compactMap { $0.accessibilityFrame?() }.filter { $0.width == 40 }
                guard slots.count == 7 else { check(false, "custom slots \(tag)"); return }
                for (index, layer, ink) in [(0, 1, inks[1]), (1, 0, inks[0]), (2, 0, inks[0])] {
                    let arc = ringPixel(sample, slot: slots[index], layer: layer, scale: scale)
                    check(rgbDistance(arc, ink) < 0.04, "custom arc \(index) \(tag)")
                }
                let label = CGRect(x: slots[0].minX - panel.frame.minX, y: 35, width: 19, height: 13)
                check(containsInk(sample, width: host.bounds.width, rect: label, ink: inks[1]), "custom caption \(tag)")
                for index in [3, 4] {
                    check(ringPixel(sample, slot: slots[index], layer: 0, scale: scale).saturationComponent < 0.12,
                          "custom gray track \(index) \(tag)")
                }
                if let path = ProcessInfo.processInfo.environment["HUD_TEST_PREVIEW"] {
                    try sample.representation(using: .png, properties: [:])?.write(to:
                        URL(fileURLWithPath: path + "colors-" + tag + ".png"))
                }
                try capture("hover-" + tag)
                try colors.resetChannel("codex")
                try await verifyTitle(inks[0], "fallback")
                try colors.resetAll()
                try await Task.sleep(for: .milliseconds(90))
                let restored = bitmap(content)
                check(matches(labels[0]) && restored.representation(using: .png, properties: [:]) ==
                      original.representation(using: .png, properties: [:]), "complete hover restoration \(tag)")
                let unchanged = try Data(contentsOf: url)
                check(unchanged == data && layoutBytes == defaults.data(forKey: OverviewStore.key),
                      "display edits leave snapshot and layout unchanged \(tag)")
            }
        }
        for (mode, suffix) in [(NSAppearance.Name.aqua, "light"), (.darkAqua, "dark")] {
            panel.appearance = NSAppearance(named: mode)
            card.appearance = panel.appearance
            let slots = try await render(timedRows, "times-" + suffix, timed: true)
            guard slots.count == 7 else { check(false, "seven timed slots"); return }
            check(matches(slots[0]) && slots[0] == "北星 · 28%\n周 28% · 01-02 00:00 重置\n日 32% · 01-02 08:23 重置\n5h 100%",
                  "mounted multi-period resets, no missing reset suffix")
            try capture("times-card-" + suffix)
            for x: CGFloat in [279, 165, 1] {
                panel.sendEvent(event(x, y: hover.isFlipped ? 51 : 5))
                check(matches(slots[Int(x / 40)]), "time row hit at \(x)")
            }
        }
        panel.appearance = nil
        card.appearance = nil
        var minute = timedRows
        var gauges = minute[0]["gauges"] as! [[String: Any]]
        gauges[0]["resets_at"] = stamp(0, 1)
        minute[0]["gauges"] = gauges
        let changedTime = try await render(minute, "minute", timed: true)
        check(matches(changedTime[0]) && changedTime[0].contains("01-02 00:01 重置") &&
              !changedTime[0].contains("00:00"), "stationary minute replacement")
        panel.sendEvent(event(17))
        let emptyTime = try await render(reference, "no-times")
        check(matches(emptyTime[0]) && !emptyTime[0].contains("重置"), "stationary removal of all times")
        var invalidRows = reference
        invalidRows[0]["gauges"] = [["period": "5h", "remaining_pct": 100, "resets_at": "1970-01-01T00:00:00Z"],
                                    ["period": "周", "remaining_pct": 28, "resets_at": "2031-01-02"]]
        let invalid = try await render(invalidRows, "invalid")
        check(matches(invalid[0]) && !invalid[0].contains("重置") && !invalid[0].contains("满额"),
              "invalid resets leave no clock row or placeholders")
        try capture("invalid-card")
        let original = try await render([row("a", 0), row("b", 91, "auth_required"), row("c", nil)], "stationary")
        check(matches(original[0]), "same ID value and alert on open card")
        var bailian = row("b", 0)
        bailian["name"] = "百炼"
        bailian["gauges"] = [["period": "月", "remaining_pct": 0, "resets_at":
            ISO8601DateFormatter().string(from: Date().addingTimeInterval(864000))]]
        bailian["credits"] = ["remaining": 0, "total": 171200]
        let cleared = try await render([bailian], "credits", timed: true)
        check(matches(cleared[0]) && cleared[0].contains("0/171.2k分") && !cleared[0].contains("需重登"), "credits and clear")
        try capture("bailian")
        card.appearance = NSAppearance(named: .darkAqua)
        try await Task.sleep(for: .milliseconds(40))
        try capture("bailian-dark")
        card.appearance = nil
        var daily = bailian
        daily["gauges"] = [["period": "周", "remaining_pct": 90], ["period": "日", "remaining_pct": 28]]
        let updated = try await render([daily], "daily")
        check(matches(updated[0]) && updated[0].contains("周 90%") && updated[0].contains("日 28%") &&
              content.rootView.ring?.title == "日", "stationary pointer sees replacement cycle and full list")
        try capture("daily-card")
        let removed = try await render([row("a", 0), row("c", nil)], "removed")
        check(matches(removed[0]) && removed[0].contains("未知"), "stationary deletion")
        _ = try await render(seven, "seven-mounted", timed: true)
        owner.mouseMoved(with: event(260, y: labelY))
        check(matches(all[6]), "seventh")
        _ = try await render(eight, "eight-mounted", timed: true)
        check(matches(two[6]), "stationary 7 to 8")
        check(hover.visibleRect.contains(hover.bounds), "overflow fully reachable")
        try capture("overflow")
        var extra = timedRows
        extra.append(["id": "south", "name": "南星", "detected": true, "gauges": [
            ["period": "周", "remaining_pct": 23, "resets_at": stamp(17, 21)],
            ["period": "日", "remaining_pct": 15, "resets_at": stamp(6, 19)]]])
        let folded = try await render(extra, "times-more", timed: true)
        check(matches(folded[6]) && content.rootView.ring?.resetTime == nil &&
              folded[6] == "alibabatokenplan · 0% · 01-02 23:54 重置\n南星 · 15% · 01-02 06:19 重置",
              "folded resets belong only to each channel minimum")
        try capture("times-overflow")
        let onlyFolded = try await render(Array(reference.prefix(6)) + extra.suffix(2), "folded-only")
        check(matches(onlyFolded[6]) && onlyFolded[6] == folded[6], "folded-only times do not add an outer row")
        _ = try await render(eight, "overflow-cleared", timed: true)
        owner.mouseMoved(with: event(283, y: labelY))
        check(matches(two[6]), "last four pt of +N")
        _ = try await render(seven, "shrink", timed: true)
        check(showing() == nil, "44pt slot shrinks to 40pt")
        try await open(260, "seventh")
        _ = try await render(eight + (1...7).map { row("more\($0)", 73) }, "many-mounted", timed: true)
        check(matches(nine[6]), "stationary overflow count")
        try capture("nine-more")
        _ = try await render(Array(seven.reversed()), "seven-back", timed: true)
        check(matches(all[6]), "stationary 8+ to 7")
        _ = try await render(rows, "three-mounted", timed: true)
        check(showing() == nil, "stationary slot disappeared")
        panel.level = .floating
        panel.setFrameOrigin(CGPoint(x: last.maxX - size.width, y: last.minY))
        try await Task.sleep(for: .milliseconds(40))
        try await open(17, "floating")
        check(matches(labels[0]) && card.frame.minY > panel.frame.maxY, "floating above bottom edge")
        print("floating: \(panel.frame) card \(card.frame) level \(card.level)")
        let exitStart = now()
        owner.mouseExited(with: event(-1))
        print(String(format: "exit %.2f ms", elapsed(exitStart)))
        check(showing() == nil, "immediate exit")
        let oldIntercept = panel.intercept
        for (type, flags) in [(NSEvent.EventType.leftMouseDown, NSEvent.ModifierFlags()), (.rightMouseDown, []),
                              (.leftMouseDown, .control), (.leftMouseDragged, [])] {
            try await open(17, "input")
            var arrived = false
            panel.intercept = { incoming in
                arrived = incoming.type == type && incoming.modifierFlags == flags && showing() == nil
                return true // keep the test from actually starting a drag or opening a menu
            }
            let context = type == .rightMouseDown || flags.contains(.control)
            let x = context ? hover.convert(point, from: nil).x : 17
            panel.sendEvent(event(x, type, flags))
            check(arrived && showing() == nil && refreshes == 2, "dismiss before passthrough \(type)")
        }
        panel.intercept = oldIntercept
        try await open(17, "move")
        panel.setFrameOrigin(CGPoint(x: last.maxX - size.width - 60, y: last.minY + 25))
        try await Task.sleep(for: .milliseconds(15))
        check(showing() == nil, "dismiss on movement")
        try await open(17, "hide")
        panel.orderOut(nil)
        check(showing() == nil, "dismiss on hide")
        panel.orderFrontRegardless()
        owner.mouseEntered(with: event(17))
        panel.orderOut(nil)
        try await Task.sleep(for: .milliseconds(130))
        check(showing() == nil, "dismiss pending on hide")
        panel.orderFrontRegardless()
        try await open(17, "expand")
        state.onToggleCollapse = { [weak state] in state?.collapsed = false }
        let expand = nodes().first { $0.accessibilityHelp?() == "展开" }
        check(expand?.accessibilityPerformPress?() == true && refreshes == 2, "press arrow without refreshing")
        try await Task.sleep(for: .milliseconds(180))
        host.layoutSubtreeIfNeeded()
        check(panel.acceptsMouseMovedEvents == priorMoved, "restore mouse movement policy")
        check(showing() == nil && panel.capsuleHover == nil, "dismiss and detach on expand")
        check(!state.collapsed && panel.allowsToolTipsWhenApplicationIsInactive == prior, "expand and restore panel default")
    }

    static func main() async throws {
        NSApplication.shared.setActivationPolicy(.prohibited)
        modelTests()
        resetTests()
        try await renderTests()
        print("CapsuleRings: \(checks - failures)/\(checks)")
        if failures > 0 { exit(1) }
    }
}
