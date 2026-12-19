import SwiftUI
import AppKit
import UniformTypeIdentifiers

final class DaemonSettingsModel: ObservableObject {
    static let fastMinuteRange = 1...60
    static let slowMinuteRange = 1...120
    static let savedHint = "已保存 · 守护进程自动热生效（无需重启）"

    @Published var providers: [DaemonProviderMeta] = DaemonProviderMeta.builtInDefaults
    @Published var fastMinutes: Int = 5
    @Published var slowMinutes: Int = 10
    @Published var timeouts: [String: Double] = DaemonSettings.defaultTimeouts
    @Published var retries: [String: Int] = DaemonSettings.defaultRetries
    @Published var providerLanes: [String: String] = DaemonSettings.defaultLanes
    @Published var message: String?
    @Published var loadError: String?

    let store: DaemonConfigStore
    let snapshotURL: URL?
    private var injectedRegistry: [DaemonProviderMeta]?

    init(
        store: DaemonConfigStore = DaemonConfigStore(),
        snapshotURL: URL? = DaemonConfigStore.defaultSnapshotURL
    ) {
        self.store = store
        self.snapshotURL = snapshotURL
    }

    func reload(registry: [DaemonProviderMeta]? = nil) {
        let baseRegistry: [DaemonProviderMeta]
        if let registry, !registry.isEmpty {
            injectedRegistry = registry
            baseRegistry = registry
        } else if let diskRegistry = DaemonConfigStore.readRegistry(from: snapshotURL) {
            baseRegistry = diskRegistry
        } else if let injectedRegistry, !injectedRegistry.isEmpty {
            baseRegistry = injectedRegistry
        } else {
            baseRegistry = DaemonProviderMeta.builtInDefaults
        }

        do {
            let loaded = try store.load(registry: baseRegistry)
            providers = DaemonConfigStore.effectiveProviders(registry: baseRegistry, settings: loaded)
            apply(loaded)
            loadError = nil
        } catch {
            providers = baseRegistry
            loadError = (error as? LocalizedError)?.errorDescription ?? "无法读取采集配置文件。"
        }
    }

    private func apply(_ settings: DaemonSettings) {
        fastMinutes = Self.minutes(settings.fastIntervalSec, in: Self.fastMinuteRange)
        slowMinutes = Self.minutes(settings.slowIntervalSec, in: Self.slowMinuteRange)
        timeouts = settings.timeouts
        retries = settings.retries
        providerLanes = settings.providerLanes
    }

    private static func minutes(_ seconds: Double, in range: ClosedRange<Int>) -> Int {
        let value = Int((seconds / 60).rounded())
        return min(max(value, range.lowerBound), range.upperBound)
    }

    func lane(for providerID: String, defaultLane: String? = nil) -> String {
        let fallback = defaultLane
            ?? providers.first(where: { $0.id == providerID })?.defaultLane
            ?? DaemonSettings.defaultLanes[providerID]
            ?? "fast"
        if let configured = providerLanes[providerID], DaemonSettings.validLanes.contains(configured) {
            return configured
        }
        return fallback == "slow" ? "slow" : "fast"
    }

    var slowLaneSummaryText: String {
        let names = providers
            .filter { lane(for: $0.id, defaultLane: $0.defaultLane) == "slow" }
            .map(\.displayName)
        return names.isEmpty ? "当前：无" : "当前：\(names.joined(separator: " · "))"
    }

    func currentSettings() -> DaemonSettings {
        var settings = DaemonSettings.defaults(for: providers)
        settings.fastIntervalSec = Double(fastMinutes) * 60
        settings.slowIntervalSec = Double(slowMinutes) * 60
        settings.timeouts = timeouts
        settings.retries = retries
        settings.providerLanes = providerLanes
        return settings
    }

    func stepFastMinutes(by delta: Int) {
        fastMinutes = min(max(fastMinutes + delta, Self.fastMinuteRange.lowerBound),
                          Self.fastMinuteRange.upperBound)
        message = nil
    }

    func stepSlowMinutes(by delta: Int) {
        slowMinutes = min(max(slowMinutes + delta, Self.slowMinuteRange.lowerBound),
                          Self.slowMinuteRange.upperBound)
        message = nil
    }

    func setFastMinutes(_ value: Int) {
        fastMinutes = min(max(value, Self.fastMinuteRange.lowerBound), Self.fastMinuteRange.upperBound)
        message = nil
    }

    func setSlowMinutes(_ value: Int) {
        slowMinutes = min(max(value, Self.slowMinuteRange.lowerBound), Self.slowMinuteRange.upperBound)
        message = nil
    }

    func stepTimeout(_ providerID: String, by delta: Double) {
        var copy = timeouts
        let fallback = providers.first(where: { $0.id == providerID })?.defaultTimeout
            ?? DaemonSettings.defaultTimeouts[providerID]
            ?? 15
        let current = copy[providerID] ?? fallback
        let next = min(max(current + delta, DaemonSettings.timeoutRange.lowerBound),
                       DaemonSettings.timeoutRange.upperBound)
        copy[providerID] = next
        timeouts = copy
        message = nil
    }

    func stepRetries(_ providerID: String, by delta: Int) {
        var copy = retries
        let fallback = providers.first(where: { $0.id == providerID })?.defaultRetries
            ?? DaemonSettings.defaultRetries[providerID]
            ?? 0
        let current = copy[providerID] ?? fallback
        let next = min(max(current + delta, DaemonSettings.retryRange.lowerBound),
                       DaemonSettings.retryRange.upperBound)
        copy[providerID] = next
        retries = copy
        message = nil
    }

    func toggleLane(_ providerID: String) {
        let current = lane(for: providerID)
        setLane(providerID, to: current == "slow" ? "fast" : "slow")
    }

    func setLane(_ providerID: String, to newLane: String) {
        let normalized = (newLane == "slow") ? "slow" : "fast"
        var copy = providerLanes
        copy[providerID] = normalized
        providerLanes = copy
        message = nil
    }

    @discardableResult
    func save() -> Bool {
        if loadError != nil {
            message = "配置文件格式损坏，请先修复后再保存。"
            return false
        }
        do {
            try store.save(currentSettings(), registry: providers)
            loadError = nil
            message = Self.savedHint
            return true
        } catch {
            message = (error as? LocalizedError)?.errorDescription ?? "保存失败。"
            return false
        }
    }

    func restoreDefaults() {
        apply(DaemonSettings.defaults(for: providers))
        message = "已恢复默认值，点击「保存采集设置」生效"
    }

    func openConfigFile() {
        do {
            if !FileManager.default.fileExists(atPath: store.fileURL.path) {
                try store.save(DaemonSettings.defaults(for: providers), registry: providers)
            }
            if !NSWorkspace.shared.open(store.fileURL) {
                throw CocoaError(.fileReadUnknown, userInfo: [NSURLErrorKey: store.fileURL])
            }
        } catch {
            message = (error as? LocalizedError)?.errorDescription ?? "无法打开配置文件。"
        }
    }
}

private enum SettingsLaneColors {
    private static func adaptive(light: UInt32, dark: UInt32) -> Color {
        Color(nsColor: NSColor(name: nil, dynamicProvider: { appearance in
            let hex = appearance.bestMatch(from: [.aqua, .darkAqua]) == .darkAqua ? dark : light
            return NSColor(
                red: CGFloat((hex >> 16) & 0xFF) / 255,
                green: CGFloat((hex >> 8) & 0xFF) / 255,
                blue: CGFloat(hex & 0xFF) / 255,
                alpha: 1
            )
        }))
    }

    static let fastText = adaptive(light: 0x0F766E, dark: 0x2DD4BF)
    static let slowText = adaptive(light: 0xB45309, dark: 0xFBBF24)
}

extension DaemonProviderMeta {
    var iconChannels: [String] {
        var seen = Set<String>()
        return channelIDs.filter { !$0.isEmpty && seen.insert($0).inserted }
    }
}

/// Native collection-settings page for the 356pt HUD card.
struct DaemonSettingsView: View {
    @ObservedObject var model: DaemonSettingsModel
    @ObservedObject var icons = ChannelIconStore()
    @State private var iconError: String?
    let onBack: () -> Void
    let onLayoutChange: () -> Void

    var body: some View {
        VStack(alignment: .leading, spacing: 10) {
            header
            intervalSection
            providerSection
            footer
        }
        .font(.system(size: 12))
        .controlSize(.small)
        .background {
            GeometryReader { proxy in
                Color.clear.onChange(of: proxy.size.height, initial: true) { _, _ in onLayoutChange() }
            }
        }
        .onAppear { model.reload() }
    }

    private var header: some View {
        HStack(spacing: 10) {
            Button(action: onBack) {
                Label("返回", systemImage: "chevron.left")
                    .foregroundStyle(.secondary)
                    .font(.system(size: 11))
            }
            Text("采集设置").font(.system(size: 13, weight: .semibold))
            Spacer()
            Button {
                model.openConfigFile()
            } label: {
                Image(systemName: "doc.text")
                    .frame(width: 20, height: 20)
                    .contentShape(Rectangle())
            }
            .help("打开 daemon-config.json")
        }
        .buttonStyle(.plain)
    }

    private var intervalSection: some View {
        VStack(alignment: .leading, spacing: 6) {
            sectionTitle("刷新周期")
            intervalRow(title: "快通道周期", subtitle: nil, minutes: model.fastMinutes, unit: "分钟",
                        presets: [1, 5, 10, 30],
                        onStep: { model.stepFastMinutes(by: $0) },
                        onPreset: { model.setFastMinutes($0) })
            intervalRow(title: "慢通道周期", subtitle: model.slowLaneSummaryText,
                        minutes: model.slowMinutes, unit: "分钟",
                        presets: [10, 20, 60],
                        onStep: { model.stepSlowMinutes(by: $0) },
                        onPreset: { model.setSlowMinutes($0) })
        }
    }

    private func intervalRow(
        title: String,
        subtitle: String?,
        minutes: Int,
        unit: String,
        presets: [Int],
        onStep: @escaping (Int) -> Void,
        onPreset: @escaping (Int) -> Void
    ) -> some View {
        VStack(alignment: .leading, spacing: 5) {
            HStack(alignment: .center, spacing: 8) {
                VStack(alignment: .leading, spacing: 1) {
                    Text(title)
                        .font(.system(size: 12, weight: .medium))
                        .lineLimit(1)
                    if let subtitle {
                        Text(subtitle)
                            .font(.system(size: 10))
                            .foregroundStyle(.secondary)
                            .lineLimit(1)
                            .truncationMode(.tail)
                    }
                }
                Spacer(minLength: 4)
                stepper("\(minutes) \(unit)", minus: { onStep(-1) }, plus: { onStep(1) })
            }
            HStack(spacing: 4) {
                ForEach(presets, id: \.self) { preset in
                    Button {
                        onPreset(preset)
                    } label: {
                        Text("\(preset)")
                            .font(.system(size: 10, weight: .medium))
                            .foregroundStyle(minutes == preset ? Color.white : Color.primary)
                            .frame(maxWidth: .infinity, minHeight: 20)
                            .background(
                                minutes == preset ? Color.accentColor : Color.primary.opacity(0.06),
                                in: RoundedRectangle(cornerRadius: 5)
                            )
                            .contentShape(Rectangle())
                    }
                    .buttonStyle(.plain)
                }
            }
        }
        .padding(.horizontal, 10)
        .padding(.vertical, 8)
        .background(Color.primary.opacity(0.06), in: RoundedRectangle(cornerRadius: 12, style: .continuous))
    }

    private var providerSection: some View {
        VStack(alignment: .leading, spacing: 6) {
            HStack {
                sectionTitle("渠道设置")
                Spacer()
                Text("点图标更换 · 仅本机即时生效")
                    .font(.system(size: 10)).foregroundStyle(.secondary)
            }
            if let iconError {
                Text(iconError).font(.system(size: 11)).foregroundStyle(.orange)
                    .fixedSize(horizontal: false, vertical: true)
            }
            VStack(spacing: 6) {
                HStack(spacing: 4) {
                    Text("渠道")
                        .font(.system(size: 10))
                        .foregroundStyle(.secondary)
                        .frame(width: 110, alignment: .leading)
                    Text("超时")
                        .font(.system(size: 10))
                        .foregroundStyle(.secondary)
                        .frame(width: 76)
                    Text("重试")
                        .font(.system(size: 10))
                        .foregroundStyle(.secondary)
                        .frame(width: 70)
                    Text("通道")
                        .font(.system(size: 10))
                        .foregroundStyle(.secondary)
                        .frame(width: 44)
                }
                ForEach(model.providers) { provider in
                    providerRow(provider)
                }
            }
            .padding(.horizontal, 10)
            .padding(.vertical, 8)
            .background(Color.primary.opacity(0.06), in: RoundedRectangle(cornerRadius: 12, style: .continuous))
        }
    }

    private func providerRow(_ provider: DaemonProviderMeta) -> some View {
        let timeout = Int((model.timeouts[provider.id] ?? provider.defaultTimeout).rounded())
        let retry = model.retries[provider.id] ?? provider.defaultRetries
        let isSlow = model.lane(for: provider.id, defaultLane: provider.defaultLane) == "slow"
        let channels = provider.iconChannels
        return HStack(spacing: 4) {
            VStack(alignment: .leading, spacing: 2) {
                if channels.count != 1 {
                    Text(provider.displayName).font(.system(size: 11, weight: .medium)).lineLimit(1)
                }
                ForEach(channels, id: \.self) { id in
                    let info = provider.channels.first { $0.id == id }
                    iconControl(id, title: info?.name ?? (channels.count == 1 ? provider.displayName : id),
                                icon: info?.icon)
                }
            }
            .frame(width: 110, alignment: .leading)
            stepper("\(timeout)s",
                    minus: { model.stepTimeout(provider.id, by: -5) },
                    plus: { model.stepTimeout(provider.id, by: 5) })
                .frame(width: 76)
            stepper("\(retry) 次",
                    minus: { model.stepRetries(provider.id, by: -1) },
                    plus: { model.stepRetries(provider.id, by: 1) })
                .frame(width: 70)
            laneCapsule(provider, isSlow: isSlow)
                .frame(width: 44)
        }
    }

    private func iconControl(_ id: String, title: String, icon: String?) -> some View {
        let customized = icons.image(for: id) != nil || icons.isDamaged(id)
        let action = customized ? "替换" : "选择"
        return HStack(spacing: 2) {
            Button {
                chooseIcon(id)
            } label: {
                HStack(spacing: 4) {
                    ChannelIcon(channelID: id, icons: icons, defaultIcon: icon)
                        .frame(width: 16, height: 16)
                        .frame(width: 24, height: 24)
                        .background(Color.primary.opacity(0.07), in: RoundedRectangle(cornerRadius: 6))
                    Text(title).font(.system(size: 11, weight: .medium)).lineLimit(1)
                        .truncationMode(.middle)
                }
                .contentShape(Rectangle())
            }
            .accessibilityLabel("\(action) \(id) 图标")
            .help("\(action) \(id) 图标…（PNG 或 JPEG）")
            if customized {
                Button {
                    do {
                        try icons.reset(id)
                        iconError = nil
                    } catch { iconError = "无法恢复默认图标，原图标已保留。" }
                } label: {
                    Image(systemName: "arrow.uturn.backward.circle")
                        .frame(width: 18, height: 22).contentShape(Rectangle())
                }
                .accessibilityLabel("恢复 \(id) 默认图标")
                .help("恢复 \(id) 默认图标")
            }
        }
        .buttonStyle(.plain)
    }

    private func chooseIcon(_ id: String) {
        let panel = NSOpenPanel()
        panel.allowedContentTypes = [.png, .jpeg]
        panel.canChooseDirectories = false
        panel.allowsMultipleSelection = false
        panel.message = "更换 \(id) 图标 · 仅本机即时生效"
        panel.prompt = "使用图标"
        panel.level = .modalPanel
        let previous = NSWorkspace.shared.frontmostApplication
        NSApp.activate(ignoringOtherApps: true)
        defer {
            if previous?.processIdentifier != ProcessInfo.processInfo.processIdentifier {
                previous?.activate()
            }
        }
        let selection = panel.runModal() == .OK ? panel.url : nil
        do {
            try icons.replace(id, with: selection)
            iconError = nil
        } catch {
            iconError = "原图标已保留。请检查写入权限，选择本机 PNG 或 JPEG（≤5 MiB，长边 ≤4096 像素）。"
        }
    }

    private func laneCapsule(_ provider: DaemonProviderMeta, isSlow: Bool) -> some View {
        Button {
            model.toggleLane(provider.id)
        } label: {
            Text(isSlow ? "慢" : "快")
                .font(.system(size: 10.5, weight: .semibold))
                .foregroundStyle(isSlow ? SettingsLaneColors.slowText : SettingsLaneColors.fastText)
                .frame(width: 40, height: 20)
                .background(
                    (isSlow ? Color.orange : Color.teal).opacity(0.15),
                    in: Capsule()
                )
                .overlay(
                    Capsule()
                        .strokeBorder((isSlow ? Color.orange : Color.teal).opacity(0.35), lineWidth: 0.6)
                )
                .contentShape(Capsule())
        }
        .buttonStyle(.plain)
        .help(isSlow ? "当前慢通道，点击切换至快通道" : "当前快通道，点击切换至慢通道")
    }

    private var footer: some View {
        VStack(alignment: .leading, spacing: 6) {
            if let loadError = model.loadError {
                Text(loadError)
                    .font(.system(size: 11))
                    .foregroundStyle(.orange)
                    .fixedSize(horizontal: false, vertical: true)
            }
            if let message = model.message {
                Text(message)
                    .font(.system(size: 11))
                    .foregroundStyle(.secondary)
                    .fixedSize(horizontal: false, vertical: true)
            }
            HStack {
                Button("恢复采集默认值") { model.restoreDefaults() }
                Spacer()
                Button("保存采集设置") { _ = model.save() }
                    .buttonStyle(.borderedProminent)
            }
        }
    }

    private func stepper(_ text: String, minus: @escaping () -> Void, plus: @escaping () -> Void) -> some View {
        HStack(spacing: 2) {
            Button(action: minus) {
                Image(systemName: "minus")
                    .font(.system(size: 9, weight: .semibold))
                    .frame(width: 18, height: 18)
                    .background(Color.primary.opacity(0.08), in: RoundedRectangle(cornerRadius: 5))
                    .contentShape(Rectangle())
            }
            Text(text)
                .font(.system(size: 11, weight: .medium))
                .lineLimit(1)
                .frame(minWidth: 34)
            Button(action: plus) {
                Image(systemName: "plus")
                    .font(.system(size: 9, weight: .semibold))
                    .frame(width: 18, height: 18)
                    .background(Color.primary.opacity(0.08), in: RoundedRectangle(cornerRadius: 5))
                    .contentShape(Rectangle())
            }
        }
        .buttonStyle(.plain)
    }

    private func sectionTitle(_ title: String) -> some View {
        Text(title)
            .font(.system(size: 10.5, weight: .semibold))
            .foregroundStyle(.secondary)
    }
}
