import SwiftUI
import AppKit

final class DaemonSettingsModel: ObservableObject {
    static let fastMinuteRange = 1...60
    static let slowMinuteRange = 1...120
    static let savedHint = "已保存 · 守护进程自动热生效（无需重启）"

    @Published var fastMinutes: Int = 5
    @Published var slowMinutes: Int = 10
    @Published var timeouts: [DaemonProvider: Double] = DaemonSettings.defaultTimeouts
    @Published var retries: [DaemonProvider: Int] = DaemonSettings.defaultRetries
    @Published var message: String?
    @Published var loadError: String?

    let store: DaemonConfigStore

    init(store: DaemonConfigStore = DaemonConfigStore()) {
        self.store = store
    }

    func reload() {
        do {
            apply(try store.load())
            loadError = nil
        } catch {
            loadError = (error as? LocalizedError)?.errorDescription ?? "无法读取采集配置文件。"
        }
    }

    private func apply(_ settings: DaemonSettings) {
        fastMinutes = Self.minutes(settings.fastIntervalSec, in: Self.fastMinuteRange)
        slowMinutes = Self.minutes(settings.slowIntervalSec, in: Self.slowMinuteRange)
        timeouts = settings.timeouts
        retries = settings.retries
    }

    private static func minutes(_ seconds: Double, in range: ClosedRange<Int>) -> Int {
        let value = Int((seconds / 60).rounded())
        return min(max(value, range.lowerBound), range.upperBound)
    }

    func currentSettings() -> DaemonSettings {
        var settings = DaemonSettings.defaults
        settings.fastIntervalSec = Double(fastMinutes) * 60
        settings.slowIntervalSec = Double(slowMinutes) * 60
        settings.timeouts = timeouts
        settings.retries = retries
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

    func stepTimeout(_ provider: DaemonProvider, by delta: Double) {
        var copy = timeouts
        let current = copy[provider] ?? DaemonSettings.defaultTimeouts[provider] ?? 15
        let next = min(max(current + delta, DaemonSettings.timeoutRange.lowerBound),
                       DaemonSettings.timeoutRange.upperBound)
        copy[provider] = next
        timeouts = copy
        message = nil
    }

    func stepRetries(_ provider: DaemonProvider, by delta: Int) {
        var copy = retries
        let current = copy[provider] ?? DaemonSettings.defaultRetries[provider] ?? 0
        let next = min(max(current + delta, DaemonSettings.retryRange.lowerBound),
                       DaemonSettings.retryRange.upperBound)
        copy[provider] = next
        retries = copy
        message = nil
    }

    @discardableResult
    func save() -> Bool {
        if loadError != nil {
            message = "配置文件格式损坏，请先修复后再保存。"
            return false
        }
        do {
            try store.save(currentSettings())
            loadError = nil
            message = Self.savedHint
            return true
        } catch {
            message = (error as? LocalizedError)?.errorDescription ?? "保存失败。"
            return false
        }
    }

    func restoreDefaults() {
        apply(DaemonSettings.defaults)
        message = "已恢复默认值，点击「保存」生效"
    }

    func openConfigFile() {
        do {
            if !FileManager.default.fileExists(atPath: store.fileURL.path) {
                try store.save(DaemonSettings.defaults)
            }
            if !NSWorkspace.shared.open(store.fileURL) {
                throw CocoaError(.fileReadUnknown, userInfo: [NSURLErrorKey: store.fileURL])
            }
        } catch {
            message = (error as? LocalizedError)?.errorDescription ?? "无法打开配置文件。"
        }
    }
}

/// Native collection-settings page for the 356pt HUD card.
struct DaemonSettingsView: View {
    @ObservedObject var model: DaemonSettingsModel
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
            intervalRow(title: "快通道周期", minutes: model.fastMinutes, unit: "分钟",
                        presets: [1, 5, 10, 30],
                        onStep: { model.stepFastMinutes(by: $0) },
                        onPreset: { model.setFastMinutes($0) })
            intervalRow(title: "慢通道 · Antigravity", minutes: model.slowMinutes, unit: "分钟",
                        presets: [10, 20, 60],
                        onStep: { model.stepSlowMinutes(by: $0) },
                        onPreset: { model.setSlowMinutes($0) })
        }
    }

    private func intervalRow(
        title: String,
        minutes: Int,
        unit: String,
        presets: [Int],
        onStep: @escaping (Int) -> Void,
        onPreset: @escaping (Int) -> Void
    ) -> some View {
        VStack(alignment: .leading, spacing: 5) {
            HStack(spacing: 8) {
                Text(title)
                    .font(.system(size: 12, weight: .medium))
                    .lineLimit(1)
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
            sectionTitle("渠道超时与重试")
            VStack(spacing: 6) {
                HStack(spacing: 8) {
                    Text("渠道")
                        .font(.system(size: 10))
                        .foregroundStyle(.secondary)
                        .frame(width: 72, alignment: .leading)
                    Text("超时")
                        .font(.system(size: 10))
                        .foregroundStyle(.secondary)
                        .frame(width: 78)
                    Text("重试")
                        .font(.system(size: 10))
                        .foregroundStyle(.secondary)
                        .frame(width: 78)
                    Spacer(minLength: 0)
                }
                ForEach(DaemonProvider.allCases) { provider in
                    providerRow(provider)
                }
            }
            .padding(.horizontal, 10)
            .padding(.vertical, 8)
            .background(Color.primary.opacity(0.06), in: RoundedRectangle(cornerRadius: 12, style: .continuous))
        }
    }

    private func providerRow(_ provider: DaemonProvider) -> some View {
        let timeout = Int((model.timeouts[provider] ?? DaemonSettings.defaultTimeouts[provider] ?? 15).rounded())
        let retry = model.retries[provider] ?? DaemonSettings.defaultRetries[provider] ?? 0
        return HStack(spacing: 8) {
            Text(provider.displayName)
                .font(.system(size: 12, weight: .medium))
                .lineLimit(1)
                .frame(width: 72, alignment: .leading)
            stepper("\(timeout)s",
                    minus: { model.stepTimeout(provider, by: -5) },
                    plus: { model.stepTimeout(provider, by: 5) })
                .frame(width: 78)
            stepper("\(retry) 次",
                    minus: { model.stepRetries(provider, by: -1) },
                    plus: { model.stepRetries(provider, by: 1) })
                .frame(width: 78)
            Spacer(minLength: 0)
        }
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
                Button("恢复默认") { model.restoreDefaults() }
                Spacer()
                Button("保存") { _ = model.save() }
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
                .frame(minWidth: 36)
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
