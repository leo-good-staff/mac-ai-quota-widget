import AppKit
import SwiftUI

// The input file must be produced by the installed daemon in plugin-smoke.sh.
private final class Offline: URLProtocol {
    override class func canInit(with request: URLRequest) -> Bool { true }
    override class func canonicalRequest(for request: URLRequest) -> URLRequest { request }
    override func startLoading() { client?.urlProtocol(self, didFailWithError: URLError(.notConnectedToInternet)) }
    override func stopLoading() {}
}

@main @MainActor
struct PluginTests {
    static func main() async throws {
        NSApplication.shared.setActivationPolicy(.prohibited)
        let url = URL(fileURLWithPath: CommandLine.arguments[1])
        let dir = url.deletingLastPathComponent()
        let config = URLSessionConfiguration.ephemeral
        config.protocolClasses = [Offline.self]
        let loader = DataLoader(quotaURL: url, manualSnapshotURL: dir.appendingPathComponent("empty.json"),
                                aoURL: URL(string: "http://fixture.invalid/v1/snapshot")!,
                                pacingConfigURL: dir.appendingPathComponent("pacing.json"),
                                injectedSession: URLSession(configuration: config))
        defer { loader.stop() }
        loader.refresh()
        for _ in 0..<100 where loader.widget == nil { try await Task.sleep(for: .milliseconds(20)) }
        guard let widget = loader.widget, widget.channels.count == 2 else { fatalError("missing runner snapshot") }
        let rings = CapsuleRing.project(widget: widget, layout: OverviewLayout(), ao: nil, aoOnline: false)
        precondition(!loader.autoRefreshEnabled && rings.map(\.title) == ["季", "日"])
        precondition(rings.map(\.remaining) == [37, 17] && rings.map(\.id) == ["north", "south"])
        precondition(rings.map { $0.layers.map(\.id) } == [["quarter", "day"], ["day", "quarter"]])
        precondition(rings[0].help.contains("北星 · 37%") && rings[1].help.contains("季 78%"))
        precondition(RefreshStreamParser.pendingChannelIDs(fromProviders: ["orb"], registry: widget.providerRegistry)
                     == ["north", "south"])
        let file = dir.appendingPathComponent("daemon-config.json")
        try Data(#"{"provider_timeouts":{"orb":28}}"#.utf8).write(to: file)
        let model = DaemonSettingsModel(store: DaemonConfigStore(fileURL: file), snapshotURL: url)
        model.reload()
        precondition(model.timeouts["orbit"] == 28 && model.providers.first?.iconChannels == ["north", "south"])
        precondition(model.providers[0].channels.map(\.name) == ["北星", "南星"])
        let colors = PeriodColorStore(fileURL: dir.appendingPathComponent("period-colors.json"))
        let quarter = PeriodRGB(hex: "#088572")!
        let local = PeriodRGB(hex: "#BE3687")!
        let registered = PeriodColorStore.declaredPeriods(in: model.providers)
        precondition(registered.map(\.id) == ["quarter", "day", "month", "week", "5h"])
        precondition(PeriodColorStore.declaredPeriods(in: [model.providers[0]]).map(\.id) == ["quarter", "day"])
        try colors.setGlobalColor(quarter, periodID: "quarter")
        try colors.setChannelColor(local, channelID: "north", periodID: "quarter")
        let custom = CapsuleRing.project(widget: widget, layout: OverviewLayout(), ao: nil, aoOnline: false,
                                         periodColors: colors)
        precondition(custom[0].layers[0].color == local.color && custom[1].layers[1].color == quarter.color)
        precondition(custom[0].layers[1].color == HUDPalette.capsuleDay)
        let icons = ChannelIconStore(directory: dir.appendingPathComponent("icons"))
        func pixels(_ i: Int) -> Data {
            let card = widget.channels[i]
            let view = ChannelIcon(channelID: card.id, icons: icons, defaultIcon: card.defaultIcon)
                .frame(width: 32, height: 32)
            let bitmap = NSBitmapImageRep(cgImage: ImageRenderer(content: view).cgImage!)
            return bitmap.representation(using: .png, properties: [:])!
        }
        let north = pixels(0), south = pixels(1)
        precondition(north != south)
        let copy = dir.appendingPathComponent("copy.png")
        try south.write(to: copy)
        try icons.replace("north", with: copy)
        precondition(pixels(0) != north && pixels(1) == south)
        try FileManager.default.removeItem(at: copy)
        try icons.reset("north")
        precondition(pixels(0) == north && pixels(1) == south)

        let defaults = UserDefaults(suiteName: "test.plugins." + UUID().uuidString)!
        let overview = OverviewSession(defaults: defaults)
        let sample = HStack(alignment: .top, spacing: 24) {
            DaemonSettingsView(model: model, icons: icons, periodColors: colors, onBack: {}, onLayoutChange: {})
                .frame(width: 332)
            VStack(alignment: .leading, spacing: 16) {
                Text("展开").font(.headline)
                HStack {
                    ForEach(widget.channels, id: \.id) { channel in
                        ProviderCard(channel: channel).frame(width: OverviewPlan.card.width)
                    }
                }.environment(\.channelIcons, icons)
                Text("折叠").font(.headline)
                CapsuleRings(loader: loader, overview: overview, icons: icons, periodColors: colors)
                    .padding(.horizontal, 14).padding(.vertical, 4)
                    .background(Color.primary.opacity(0.06), in: Capsule())
                Text("悬停").font(.headline)
                ForEach(custom) { ring in CapsuleCard(ring: ring, icons: icons) }
            }
        }
        .padding(20)
        .background(Color(nsColor: .windowBackgroundColor))
        .environment(\.accessibilityEnabled, true)
        let host = NSHostingView(rootView: sample)
        let panel = NSPanel(contentRect: .zero, styleMask: [.borderless, .nonactivatingPanel],
                            backing: .buffered, defer: false)
        panel.appearance = NSAppearance(named: .aqua)
        panel.contentView = host
        defer { panel.contentView = nil }
        panel.setContentSize(host.fittingSize)
        try await Task.sleep(for: .milliseconds(200))
        host.layoutSubtreeIfNeeded()
        let nodes = (host.accessibilityChildren() ?? []).map { $0 as AnyObject }
        let labels = nodes.compactMap { $0.accessibilityLabel?() }
        precondition(labels.contains("选择 north 图标") && labels.contains("选择 south 图标"))
        precondition(labels.contains(rings[0].help) && labels.contains(rings[1].help))
        let values = nodes.compactMap { node -> String? in node.accessibilityValue?() as String? }
        precondition(["北星", "南星", "季", "日", "37%", "17%"].allSatisfy(values.contains))
        let image = host.bitmapImageRepForCachingDisplay(in: host.bounds)!
        host.cacheDisplay(in: host.bounds, to: image)
        try image.representation(using: .png, properties: [:])!.write(to: URL(fileURLWithPath: CommandLine.arguments[2]))
        print("HUD: settings, expanded, capsule, hover, PNG replace/reset, independent IDs passed")
    }
}
