import SwiftUI
import AppKit
import UniformTypeIdentifiers

final class DaemonSettingsModel: ObservableObject {
    static let savedHint = "已保存 · 守护进程自动热生效（无需重启）"

    @Published var providers: [DaemonProviderMeta] = DaemonProviderMeta.builtInDefaults
    @Published var pollingLanes = DaemonSettings.initialLanes
    @Published var renaming: String?
    @Published var renameText = ""
    @Published var deleting: String?
    @Published var destination: String?
    private var baseline = DaemonSettings.defaults
    private var reassignments: [String:String] = [:]
    private var isResetDraft = false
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
            providers = baseRegistry
            apply(loaded)
            loadError = nil
        } catch {
            providers = baseRegistry
            loadError = (error as? LocalizedError)?.errorDescription ?? "无法读取采集配置文件。"
        }
    }

    private func apply(_ settings: DaemonSettings, reset: Bool = false) {
        if !reset { baseline = settings }
        isResetDraft = reset
        reassignments.removeAll()
        renaming = nil
        deleting = nil
        destination = nil
        message = nil
        pollingLanes = settings.pollingLanes
        timeouts = settings.timeouts
        retries = settings.retries
        providerLanes = settings.providerLanes
    }

    func lane(for providerID: String) -> String {
        providerLanes[providerID] ?? pollingLanes[0].id
    }

    func count(_ id: String) -> Int {
        providerLanes.values.filter { $0 == id }.count
    }

    func menuTitle(_ lane: PollingLane) -> String {
        let duplicate = pollingLanes.contains {
            $0.id != lane.id && $0.name == lane.name && $0.minutes == lane.minutes
        }
        return "\(lane.name) · \(lane.minutes)分钟" + (duplicate ? " · \(lane.id)" : "")
    }

    func setMinutes(_ id: String, _ minutes: Int) {
        guard let index = pollingLanes.firstIndex(where: { $0.id == id }) else { return }
        pollingLanes[index].intervalSec = Double(min(120, max(1, minutes))) * 60
        message = nil
    }

    func addLane() {
        guard commitRename() else { return }
        var id: String
        repeat { id = "lane-" + UUID().uuidString.prefix(8).lowercased() }
        while pollingLanes.contains(where: { $0.id == id }) || reassignments[id] != nil
        pollingLanes.append(PollingLane(id: id, name: "通道 \(pollingLanes.count + 1)", intervalSec: 300))
        beginRename(id)
    }

    func beginRename(_ id: String) {
        guard commitRename(), let row = pollingLanes.first(where: { $0.id == id }) else { return }
        deleting = nil
        renameText = row.name
        renaming = id
        message = nil
    }

    @discardableResult
    func commitRename() -> Bool {
        guard let id = renaming, let index = pollingLanes.firstIndex(where: { $0.id == id }) else { return true }
        let name = renameText.trimmingCharacters(in: .whitespacesAndNewlines)
        guard PollingLane.validName(name) else {
            message = "通道名须为 1–24 个可打印字符。"
            return false
        }
        pollingLanes[index].name = name
        renaming = nil
        message = nil
        return true
    }

    func requestDeletion(_ id: String) {
        guard pollingLanes.count > 1, commitRename() else { return }
        if count(id) == 0 && !reassignments.values.contains(id) {
            deleteLane(id, reassignTo: nil)
        } else {
            destination = nil
            deleting = id
        }
    }

    func deleteLane(_ id: String, reassignTo target: String?) {
        guard pollingLanes.count > 1, pollingLanes.contains(where: { $0.id == id }) else { return }
        if let target, target != id, pollingLanes.contains(where: { $0.id == target }) {
            reassignments = reassignments.mapValues { $0 == id ? target : $0 }
            reassignments[id] = target
            providerLanes = providerLanes.mapValues { $0 == id ? target : $0 }
        } else if count(id) != 0 || reassignments.values.contains(id) { return }
        pollingLanes.removeAll { $0.id == id }
        deleting = nil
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

    func setLane(_ providerID: String, to newLane: String) {
        providerLanes[providerID] = newLane
        message = nil
    }

    @discardableResult
    func save() -> Bool {
        if loadError != nil {
            message = "配置文件格式损坏，请先修复后再保存。"
            return false
        }
        do {
            guard commitRename() else { return false }
            let draft = DaemonSettings(pollingLanes: pollingLanes, timeouts: timeouts,
                                       retries: retries, providerLanes: providerLanes)
            apply(try store.save(draft, registry: providers, baseline: baseline,
                                 reassignments: reassignments, reset: isResetDraft))
            loadError = nil
            message = Self.savedHint
            return true
        } catch {
            message = (error as? LocalizedError)?.errorDescription ?? "保存失败。"
            return false
        }
    }

    func restoreDefaults() {
        apply(DaemonSettings.defaults(for: providers), reset: true)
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
    static let fastText = PeriodColorStore.adaptive(light: 0x0F766E, dark: 0x2DD4BF)
    static let slowText = PeriodColorStore.adaptive(light: 0xB45309, dark: 0xFBBF24)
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
    var periodColors = PeriodColorStore()
    @State private var showPeriodChannels = false
    @State private var iconError: String?
    let onBack: () -> Void
    let onLayoutChange: () -> Void

    private var providerHeight: CGFloat {
        if showPeriodChannels { return 86 }
        if model.loadError != nil || model.message != nil { return 180 }
        // Keep the original two-lane viewport. Each additional visible row uses 28pt.
        let editing = model.renaming != nil || model.deleting != nil
        let rows = model.pollingLanes.count > 3 ? 3 : model.pollingLanes.count + (editing ? 1 : 0)
        return 356 - 28 * CGFloat(max(0, rows - 2))
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 10) {
            header
            intervalSection
            ViewThatFits(in: .vertical) {
                providerSection.fixedSize(horizontal: false, vertical: true)
                ScrollView { providerSection }.frame(height: showPeriodChannels ? 86 : 180)
            }
            .frame(maxHeight: providerHeight)
            PeriodColorSettings(providers: model.providers, icons: icons, colors: periodColors,
                                expanded: $showPeriodChannels)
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
        VStack(alignment: .leading, spacing: 5) {
            HStack {
                sectionTitle("采集通道")
                Spacer()
                Button(action: model.addLane) { Label("新增通道", systemImage: "plus") }
                    .buttonStyle(.plain).foregroundStyle(Color.accentColor)
            }
            Group {
                if model.pollingLanes.count > 3 {
                    ScrollViewReader { reader in
                        ScrollView { laneRows }
                            .frame(height: 84)
                            .onChange(of: model.renaming ?? model.deleting, initial: true) { _, id in
                                if let id { reader.scrollTo(id, anchor: .bottom) }
                            }
                    }
                } else { laneRows }
            }
            .padding(.horizontal, 10).padding(.vertical, 5)
            .background(Color.primary.opacity(0.06), in: RoundedRectangle(cornerRadius: 12))
        }
    }

    private var laneRows: some View {
        VStack(spacing: 0) {
            ForEach(model.pollingLanes) { row in
                VStack(spacing: 0) {
                    HStack(spacing: 6) {
                        if model.renaming == row.id {
                            TextField("通道名", text: $model.renameText)
                                .onSubmit { model.commitRename() }
                        } else {
                            Text(row.name).fontWeight(.medium).lineLimit(1).help(row.name)
                            Text("\(model.count(row.id)) 个").font(.caption).foregroundStyle(.secondary)
                            Spacer(minLength: 0)
                        }
                        stepper("\(row.minutes) 分钟",
                                minus: { model.setMinutes(row.id, row.minutes - 1) },
                                plus: { model.setMinutes(row.id, row.minutes + 1) })
                        Button {
                            if model.renaming == row.id { model.commitRename() }
                            else { model.beginRename(row.id) }
                        } label: {
                            Image(systemName: model.renaming == row.id ? "checkmark" : "pencil")
                                .frame(width: 20, height: 22).contentShape(Rectangle())
                        }.help(model.renaming == row.id ? "完成改名" : "改名与预设")
                        Button { model.requestDeletion(row.id) } label: {
                            Image(systemName: "trash").frame(width: 20, height: 22).contentShape(Rectangle())
                        }.disabled(model.pollingLanes.count == 1).help("删除 \(row.name)")
                    }.buttonStyle(.plain).frame(height: 28)
                    if model.renaming == row.id {
                        HStack(spacing: 4) {
                            ForEach([1, 5, 10, 20, 60], id: \.self) { n in
                                Button { model.setMinutes(row.id, n) } label: {
                                    Text("\(n)").frame(maxWidth: .infinity, minHeight: 19)
                                        .foregroundStyle(row.minutes == n ? Color.white : .primary)
                                        .background(row.minutes == n ? Color.accentColor : .primary.opacity(0.06),
                                                    in: RoundedRectangle(cornerRadius: 5))
                                }
                            }
                        }.buttonStyle(.plain).padding(.vertical, 3)
                    } else if model.deleting == row.id {
                        HStack(spacing: 5) {
                            Text("改派至")
                            Menu {
                                forEachLane(excluding: row.id) { model.destination = $0 }
                            } label: {
                                Text(model.pollingLanes.first { $0.id == model.destination }?.name ?? "选择通道")
                                    .lineLimit(1)
                            }
                            Button("取消") { model.deleting = nil }
                            Button("确认删除", role: .destructive) {
                                model.deleteLane(row.id, reassignTo: model.destination)
                            }.disabled(model.destination == nil)
                        }.frame(height: 28)
                    }
                }.id(row.id)
            }
        }
    }

    private func forEachLane(excluding: String? = nil, select: @escaping (String) -> Void) -> some View {
        ForEach(model.pollingLanes.filter { $0.id != excluding }) { row in
            Button(model.menuTitle(row)) { select(row.id) }
        }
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
                        .frame(width: 94, alignment: .leading)
                    Text("超时")
                        .font(.system(size: 10))
                        .foregroundStyle(.secondary)
                        .frame(width: 68)
                    Text("重试")
                        .font(.system(size: 10))
                        .foregroundStyle(.secondary)
                        .frame(width: 62)
                    Text("通道")
                        .font(.system(size: 10))
                        .foregroundStyle(.secondary)
                        .frame(width: 76)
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
        let isSlow = model.lane(for: provider.id) == "slow"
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
            .frame(width: 94, alignment: .leading)
            stepper("\(timeout)s",
                    minus: { model.stepTimeout(provider.id, by: -5) },
                    plus: { model.stepTimeout(provider.id, by: 5) })
                .frame(width: 68)
            stepper("\(retry) 次",
                    minus: { model.stepRetries(provider.id, by: -1) },
                    plus: { model.stepRetries(provider.id, by: 1) })
                .frame(width: 62)
            laneCapsule(provider, isSlow: isSlow)
                .frame(width: 76)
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
        let current = model.pollingLanes.first { $0.id == model.lane(for: provider.id) }
        return Menu {
            forEachLane { model.setLane(provider.id, to: $0) }
        } label: {
            Text(current?.name ?? "").lineLimit(1)
        }
        .menuStyle(.borderlessButton)
        .font(.system(size: 10.5, weight: .semibold))
        .foregroundStyle(isSlow ? SettingsLaneColors.slowText : SettingsLaneColors.fastText)
        .padding(.horizontal, 4).frame(width: 76, height: 21)
        .background((isSlow ? Color.orange : Color.teal).opacity(0.15), in: Capsule())
        .overlay(Capsule().strokeBorder((isSlow ? Color.orange : Color.teal).opacity(0.35), lineWidth: 0.6))
        .help(current.map(model.menuTitle) ?? "")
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
                    .frame(width: 16, height: 18)
                    .background(Color.primary.opacity(0.08), in: RoundedRectangle(cornerRadius: 5))
                    .contentShape(Rectangle())
            }
            Text(text)
                .font(.system(size: 11, weight: .medium))
                .lineLimit(1)
                .minimumScaleFactor(0.85).frame(minWidth: 24)
            Button(action: plus) {
                Image(systemName: "plus")
                    .font(.system(size: 9, weight: .semibold))
                    .frame(width: 16, height: 18)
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

struct PeriodColorSettings: View {
    @State private var overflows = false

    static func summary(_ providers: [Meta], _ colors: PeriodColorStore) -> String {
        var declared = Set<String>(), changed = Set<String>()
        for provider in providers {
            for id in provider.iconChannels {
                let periods = PeriodColorStore.declaredPeriods(for: id, in: provider)
                guard !periods.isEmpty else { continue }
                declared.insert(id)
                if periods.contains(where: { colors.overrides(id)[$0.id] != nil }) {
                    changed.insert(id)
                }
            }
        }
        return "已改 \(changed.count)/\(declared.count)"
    }

    typealias Meta = DaemonProviderMeta
    let providers: [Meta]
    let icons: ChannelIconStore
    @ObservedObject var colors: PeriodColorStore
    @Binding var expanded: Bool
    @State private var error: String?

    var body: some View {
        let periods = PeriodColorStore.declaredPeriods(in: providers)
        VStack(alignment: .leading, spacing: 5) {
            HStack(spacing: 6) {
                Text("周期配色").fontWeight(.semibold)
                preview(periods)
                Text("仅本机即时生效").font(.system(size: 10)).foregroundStyle(.secondary)
                Spacer()
                if colors.hasAnyCustomization || colors.isDamaged {
                    Button("全部还原") { save { try colors.resetAll() } }
                }
            }
            if colors.isDamaged {
                Text("配色文件损坏，全部还原后可重新设置。").foregroundStyle(.orange)
            }
            if let error { Text(error).foregroundStyle(.orange) }
            if periods.count > 4 {
                ScrollView { grid(periods) }.frame(height: 52)
            } else {
                grid(periods)
            }
            HStack {
                Button { expanded.toggle() } label: {
                    HStack(spacing: 5) {
                        Image(systemName: expanded ? "chevron.down" : "chevron.right").frame(width: 10)
                        Text("按渠道单独覆盖")
                        Text("· " + Self.summary(providers, colors)).foregroundStyle(.secondary)
                        Spacer()
                    }.contentShape(Rectangle())
                }.buttonStyle(.plain).accessibilityLabel("按渠道单独覆盖")
                if expanded && overflows { Text("可滚动").foregroundStyle(.secondary) }
            }
            if expanded {
                ScrollView {
                    VStack(alignment: .leading, spacing: 6) {
                        ForEach(providers) { provider in
                            ForEach(provider.iconChannels, id: \.self) { id in
                                channel(id, in: provider)
                            }
                        }
                    }
                    .background {
                        GeometryReader { proxy in
                            Color.clear.onChange(of: proxy.size.height, initial: true) { _, height in
                                overflows = height > 126
                            }
                        }
                    }
                }.frame(height: 126).scrollIndicators(overflows ? .visible : .hidden)
            }
        }
        .font(.system(size: 11))
    }

    @ViewBuilder private func channel(_ id: String, in provider: Meta) -> some View {
        let periods = PeriodColorStore.declaredPeriods(for: id, in: provider)
        let info = provider.channels.first { $0.id == id }
        if !periods.isEmpty {
            VStack(alignment: .leading, spacing: 2) {
                HStack(spacing: 5) {
                    ChannelIcon(channelID: id, icons: icons, defaultIcon: info?.icon).frame(width: 14, height: 14)
                    Text(verbatim: info?.name ?? id).fontWeight(.medium).lineLimit(1)
                    if info?.name != id {
                        Text(verbatim: id).foregroundStyle(.secondary).lineLimit(1).truncationMode(.middle)
                    }
                    preview(periods, channel: id)
                    Spacer()
                    if !colors.overrides(id).isEmpty {
                        Button("还原渠道") { save { try colors.resetChannel(id) } }
                    }
                }
                grid(periods, channel: id)
            }
            .padding(5)
            .background(Color.primary.opacity(0.05), in: RoundedRectangle(cornerRadius: 8))
        }
    }

    private func preview(_ periods: [Meta.Period], channel: String? = nil) -> some View {
        ZStack {
            ForEach(Array(periods.prefix(3).enumerated()), id: \.element.id) { index, period in
                Circle().strokeBorder(colors.color(channelID: channel, periodID: period.id, label: period.label),
                                      lineWidth: 2).padding(CGFloat(index) * 3)
            }
        }.frame(width: 19, height: 19).accessibilityHidden(true)
    }

    private func grid(_ periods: [Meta.Period], channel: String? = nil) -> some View {
        Grid(alignment: .leading, horizontalSpacing: 10, verticalSpacing: 3) {
            ForEach(Array(stride(from: 0, to: periods.count, by: 4)), id: \.self) { start in
                GridRow {
                    ForEach(Array(periods.dropFirst(start).prefix(4)), id: \.id) { period in
                        cell(period, channel: channel)
                    }
                }
            }
        }
        .frame(maxWidth: .infinity, alignment: .leading)
        .disabled(colors.isDamaged)
    }

    private func cell(_ period: Meta.Period, channel: String?) -> some View {
        let key = period.id
        let title = "\(channel ?? "全局") \(key)"
        let tint = colors.color(channelID: channel, periodID: key, label: period.label)
        let hasOverride = channel.map { colors.overrides($0)[key] != nil }
            ?? (colors.customColor(channelID: nil, key: key) != nil)
        return HStack(spacing: 3) {
            PeriodWell(title: title, tint: tint) { rgb in
                save {
                    if let channel { try colors.setChannelColor(rgb, channelID: channel, periodID: key) }
                    else { try colors.setGlobalColor(rgb, periodID: key) }
                }
            }.frame(width: 21, height: 21)
            Text(verbatim: period.label).lineLimit(1).minimumScaleFactor(0.7).foregroundStyle(tint)
            if hasOverride {
                Spacer(minLength: 0)
                Button {
                    save {
                        if let channel { try colors.resetChannelColor(channelID: channel, periodID: key) }
                        else { try colors.resetGlobalColor(periodID: key) }
                    }
                } label: {
                    Image(systemName: "arrow.uturn.backward.circle").frame(width: 15, height: 18)
                }.buttonStyle(.plain).accessibilityLabel("还原 \(title)")
            }
        }
        .frame(width: 70, height: 24, alignment: .leading)
        .help(title)
    }

    private func save(_ update: () throws -> Void) {
        do { try update(); error = nil }
        catch { self.error = "无法保存配色，请检查本机文件权限。" }
    }
}

private struct PeriodWell: NSViewRepresentable {
    let title: String
    let tint: Color
    let change: (PeriodRGB) -> Void
    @Environment(\.isEnabled) private var enabled

    final class Well: NSColorWell {
        private static weak var panelOwner: Well?
        var change: ((PeriodRGB) -> Void)?

        // AppKit normally allows Shift-click to bind multiple wells to one color panel.
        override func activate(_ exclusive: Bool) {
            super.activate(true)
            Self.panelOwner = self
        }

        override var mouseDownCanMoveWindow: Bool { false }
        override func acceptsFirstMouse(for event: NSEvent?) -> Bool { true }

        override func mouseDown(with event: NSEvent) {
            if Self.panelOwner !== self { Self.panelOwner?.dismiss() }
            if NSApp.activationPolicy() != .prohibited { NSApp.activate() }
            super.mouseDown(with: event)
        }

        @objc func picked() {
            if let rgb = PeriodRGB(color) { change?(rgb) }
        }

        func dismiss() {
            // The minimal popover is owned by AppKit. Only an active well owns the shared panel.
            guard Self.panelOwner === self, isActive else { return }
            Self.panelOwner = nil
            deactivate()
            if NSColorPanel.sharedColorPanelExists { NSColorPanel.shared.orderOut(nil) }
        }

        override func viewWillMove(toWindow newWindow: NSWindow?) {
            if newWindow == nil { dismiss() }
            super.viewWillMove(toWindow: newWindow)
        }

        override func viewDidHide() {
            super.viewDidHide()
            dismiss()
        }
    }

    func makeNSView(context: Context) -> Well {
        let well = Well(frame: .zero)
        well.colorWellStyle = .minimal
        well.supportsAlpha = false
        well.isContinuous = true
        well.target = well
        well.action = #selector(Well.picked)
        return well
    }

    func sizeThatFits(_ proposal: ProposedViewSize, nsView: Well, context: Context) -> CGSize? {
        CGSize(width: 21, height: 21)
    }

    func updateNSView(_ well: Well, context: Context) {
        well.setAccessibilityLabel(title)
        well.isEnabled = enabled
        well.change = change
        let color = tint == .secondary ? NSColor.secondaryLabelColor : NSColor(tint)
        if PeriodRGB(well.color) != PeriodRGB(color) { well.color = color }
    }

    static func dismantleNSView(_ well: Well, coordinator: ()) {
        well.change = nil
        well.dismiss()
    }
}
