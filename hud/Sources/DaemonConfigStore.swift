import Foundation
import Darwin

enum DaemonProvider {
    static let aliases: [String: String] = [
        "codex": "codex",
        "antigravity": "antigravity",
        "agy": "antigravity",
        "agy-gemini": "antigravity",
        "agy-claude": "antigravity",
        "kimi": "kimi",
        "kimi-code": "kimi",
        "alibabatokenplan": "alibabatokenplan",
        "bailian": "alibabatokenplan",
        "minimax": "minimax",
        "workbuddy": "workbuddy",
        "codebuddy": "workbuddy"
    ]

    static func isValidID(_ raw: String) -> Bool {
        let chars = Array(raw)
        guard !chars.isEmpty, chars.count <= 48 else { return false }
        guard let first = chars.first, first.isASCII && (first.isLowercase || first.isNumber) else {
            return false
        }
        return chars.allSatisfy { ch in
            ch.isASCII && (ch.isLowercase || ch.isNumber || ch == "_" || ch == "-")
        }
    }

    static func canonical(_ raw: String) -> String? {
        let cleaned = raw.trimmingCharacters(in: .whitespacesAndNewlines).lowercased()
        if let aliased = aliases[cleaned] { return aliased }
        return isValidID(cleaned) ? cleaned : nil
    }
}

enum DaemonConfigError: LocalizedError, Equatable {
    case corrupt(path: String)
    case invalid(String)

    var errorDescription: String? {
        switch self {
        case .corrupt(let path):
            return "采集配置文件格式损坏，已保留原文件（\(path)），请修复后重试。"
        case .invalid(let reason):
            return reason
        }
    }
}

/// Effective collection settings shared with ai-quota-daemon and ai-quota-tui.
struct DaemonSettings: Equatable {
    static let schemaVersion = 1
    static let defaultFastIntervalSec: Double = 300
    static let defaultSlowIntervalSec: Double = 600
    static let fastIntervalRange: ClosedRange<Double> = 60...3600
    static let slowIntervalRange: ClosedRange<Double> = 60...7200
    static let timeoutRange: ClosedRange<Double> = 5...180
    static let retryRange: ClosedRange<Int> = 0...3
    static let validLanes: Set<String> = ["fast", "slow"]

    static let defaultTimeouts: [String: Double] = Dictionary(
        uniqueKeysWithValues: DaemonProviderMeta.builtInDefaults.map { ($0.id, $0.defaultTimeout) }
    )
    static let defaultRetries: [String: Int] = Dictionary(
        uniqueKeysWithValues: DaemonProviderMeta.builtInDefaults.map { ($0.id, $0.defaultRetries) }
    )
    static let defaultLanes: [String: String] = Dictionary(
        uniqueKeysWithValues: DaemonProviderMeta.builtInDefaults.map { ($0.id, $0.defaultLane) }
    )

    var fastIntervalSec: Double = DaemonSettings.defaultFastIntervalSec
    var slowIntervalSec: Double = DaemonSettings.defaultSlowIntervalSec
    var timeouts: [String: Double] = DaemonSettings.defaultTimeouts
    var retries: [String: Int] = DaemonSettings.defaultRetries
    var providerLanes: [String: String] = DaemonSettings.defaultLanes

    static var defaults: DaemonSettings { defaults() }

    static func defaults(for registry: [DaemonProviderMeta] = DaemonProviderMeta.builtInDefaults) -> DaemonSettings {
        let base = registry.isEmpty ? DaemonProviderMeta.builtInDefaults : registry
        var timeouts: [String: Double] = [:]
        var retries: [String: Int] = [:]
        var lanes: [String: String] = [:]
        for meta in base {
            timeouts[meta.id] = meta.defaultTimeout
            retries[meta.id] = meta.defaultRetries
            lanes[meta.id] = DaemonSettings.validLanes.contains(meta.defaultLane) ? meta.defaultLane : "fast"
        }
        return DaemonSettings(
            fastIntervalSec: defaultFastIntervalSec,
            slowIntervalSec: defaultSlowIntervalSec,
            timeouts: timeouts,
            retries: retries,
            providerLanes: lanes
        )
    }

    func lane(for id: String, defaultLane: String = "fast") -> String {
        let key = DaemonProvider.canonical(id) ?? id.lowercased()
        if let configured = providerLanes[key], DaemonSettings.validLanes.contains(configured) {
            return configured
        }
        if let builtIn = DaemonSettings.defaultLanes[key], DaemonSettings.validLanes.contains(builtIn) {
            return builtIn
        }
        return defaultLane == "slow" ? "slow" : "fast"
    }

    func validated(for registry: [DaemonProviderMeta] = DaemonProviderMeta.builtInDefaults) throws -> DaemonSettings {
        var result = self
        guard result.fastIntervalSec.isFinite,
              DaemonSettings.fastIntervalRange.contains(result.fastIntervalSec) else {
            throw DaemonConfigError.invalid("快通道周期须在 60 到 3600 秒之间。")
        }
        guard result.slowIntervalSec.isFinite,
              DaemonSettings.slowIntervalRange.contains(result.slowIntervalSec) else {
            throw DaemonConfigError.invalid("慢通道周期须在 60 到 7200 秒之间。")
        }

        let active = registry.isEmpty ? DaemonProviderMeta.builtInDefaults : registry
        let names = Dictionary(uniqueKeysWithValues: active.map { ($0.id, $0.displayName) })

        var normalizedTimeouts: [String: Double] = [:]
        for (rawKey, timeout) in result.timeouts {
            guard let key = DaemonProvider.canonical(rawKey) else {
                throw DaemonConfigError.invalid("无效的渠道 ID：\(rawKey)")
            }
            let label = names[key] ?? key.capitalized
            guard timeout.isFinite, DaemonSettings.timeoutRange.contains(timeout) else {
                throw DaemonConfigError.invalid("\(label) 超时须在 5 到 180 秒之间。")
            }
            normalizedTimeouts[key] = timeout
        }

        var normalizedRetries: [String: Int] = [:]
        for (rawKey, retry) in result.retries {
            guard let key = DaemonProvider.canonical(rawKey) else {
                throw DaemonConfigError.invalid("无效的渠道 ID：\(rawKey)")
            }
            let label = names[key] ?? key.capitalized
            guard DaemonSettings.retryRange.contains(retry) else {
                throw DaemonConfigError.invalid("\(label) 重试次数须在 0 到 3 次之间。")
            }
            normalizedRetries[key] = retry
        }

        var normalizedLanes: [String: String] = [:]
        for (rawKey, rawLane) in result.providerLanes {
            guard let key = DaemonProvider.canonical(rawKey) else {
                throw DaemonConfigError.invalid("无效的渠道 ID：\(rawKey)")
            }
            let lane = rawLane.trimmingCharacters(in: .whitespacesAndNewlines).lowercased()
            let label = names[key] ?? key.capitalized
            guard DaemonSettings.validLanes.contains(lane) else {
                throw DaemonConfigError.invalid("\(label) 通道类型须为 fast 或 slow。")
            }
            normalizedLanes[key] = lane
        }

        for meta in active {
            if normalizedTimeouts[meta.id] == nil {
                normalizedTimeouts[meta.id] = meta.defaultTimeout
            }
            if normalizedRetries[meta.id] == nil {
                normalizedRetries[meta.id] = meta.defaultRetries
            }
            if normalizedLanes[meta.id] == nil {
                normalizedLanes[meta.id] = DaemonSettings.validLanes.contains(meta.defaultLane) ? meta.defaultLane : "fast"
            }
        }

        result.timeouts = normalizedTimeouts
        result.retries = normalizedRetries
        result.providerLanes = normalizedLanes
        return result
    }
}

/// Reads and writes ~/.config/ai-quota-hud/daemon-config.json.
///
/// Uses the same daemon-config.json.lock flock and the same mkstemp + rename
/// atomic replace as the Python daemon and the TUI, so the three writers never
/// clobber each other. Unknown keys are preserved and a corrupt file is never
/// overwritten.
final class DaemonConfigStore {
    static let fileName = "daemon-config.json"
    static let lockFileName = "daemon-config.json.lock"
    static let snapshotFileName = "quota-snapshot.json"

    static var defaultURL: URL {
        FileManager.default.homeDirectoryForCurrentUser
            .appendingPathComponent(".config/ai-quota-hud/\(fileName)")
    }

    static var defaultSnapshotURL: URL {
        FileManager.default.homeDirectoryForCurrentUser
            .appendingPathComponent(".config/ai-quota-hud/\(snapshotFileName)")
    }

    let fileURL: URL

    init(fileURL: URL = DaemonConfigStore.defaultURL) {
        self.fileURL = fileURL
    }

    var lockURL: URL {
        fileURL.deletingLastPathComponent().appendingPathComponent(DaemonConfigStore.lockFileName)
    }

    static func readRegistry(from snapshotURL: URL?) -> [DaemonProviderMeta]? {
        guard let snapshotURL,
              let data = try? Data(contentsOf: snapshotURL),
              let object = try? JSONSerialization.jsonObject(with: data),
              let root = object as? [String: Any] else {
            return nil
        }
        let parsed = DaemonProviderMeta.parseList(from: root)
        return parsed.isEmpty ? nil : parsed
    }

    static func loadRegistry(from snapshotURL: URL?) -> [DaemonProviderMeta] {
        readRegistry(from: snapshotURL) ?? DaemonProviderMeta.builtInDefaults
    }

    static func effectiveProviders(
        registry: [DaemonProviderMeta],
        settings: DaemonSettings
    ) -> [DaemonProviderMeta] {
        var result = registry.isEmpty ? DaemonProviderMeta.builtInDefaults : registry
        var seen = Set(result.map(\.id))
        let extraKeys = Set(settings.timeouts.keys)
            .union(settings.retries.keys)
            .union(settings.providerLanes.keys)
            .filter { !seen.contains($0) && DaemonProvider.isValidID($0) }
            .sorted()
        for key in extraKeys {
            seen.insert(key)
            let defaultLane = settings.providerLanes[key] == "slow" ? "slow" : "fast"
            let defaultTimeout = settings.timeouts[key] ?? 15
            let defaultRetries = settings.retries[key] ?? 0
            result.append(DaemonProviderMeta(
                id: key,
                displayName: key.capitalized,
                channelIDs: [key],
                defaultLane: defaultLane,
                defaultTimeout: defaultTimeout,
                defaultRetries: defaultRetries,
                detected: false
            ))
        }
        return result
    }

    func load(registry: [DaemonProviderMeta] = DaemonProviderMeta.builtInDefaults) throws -> DaemonSettings {
        let document = try readDocument()
        return Self.settings(from: document, registry: registry)
    }

    @discardableResult
    func save(
        _ settings: DaemonSettings,
        registry: [DaemonProviderMeta] = DaemonProviderMeta.builtInDefaults
    ) throws -> DaemonSettings {
        let validated = try settings.validated(for: registry)
        try withLock {
            var document = try readDocument()
            document["version"] = DaemonSettings.schemaVersion
            document["fast_interval_sec"] = validated.fastIntervalSec
            document["slow_interval_sec"] = validated.slowIntervalSec
            document["provider_timeouts"] = Self.merged(
                document["provider_timeouts"],
                canonical: validated.timeouts.reduce(into: [String: Any]()) { $0[$1.key] = $1.value }
            )
            document["provider_retries"] = Self.merged(
                document["provider_retries"],
                canonical: validated.retries.reduce(into: [String: Any]()) { $0[$1.key] = $1.value }
            )
            document["provider_lanes"] = Self.merged(
                document["provider_lanes"],
                canonical: validated.providerLanes.reduce(into: [String: Any]()) { $0[$1.key] = $1.value }
            )
            let data = try JSONSerialization.data(
                withJSONObject: document,
                options: [.prettyPrinted, .sortedKeys]
            )
            try writeAtomically(data)
        }
        return validated
    }

    @discardableResult
    func reset(registry: [DaemonProviderMeta] = DaemonProviderMeta.builtInDefaults) throws -> DaemonSettings {
        try save(DaemonSettings.defaults(for: registry), registry: registry)
    }

    // MARK: - Internals

    private func readDocument() throws -> [String: Any] {
        guard FileManager.default.fileExists(atPath: fileURL.path) else { return [:] }
        let data: Data
        do {
            data = try Data(contentsOf: fileURL)
        } catch {
            throw DaemonConfigError.corrupt(path: fileURL.path)
        }
        guard !data.isEmpty,
              let object = try? JSONSerialization.jsonObject(with: data),
              let document = object as? [String: Any] else {
            throw DaemonConfigError.corrupt(path: fileURL.path)
        }
        return document
    }

    private static func settings(
        from document: [String: Any],
        registry: [DaemonProviderMeta]
    ) -> DaemonSettings {
        var settings = DaemonSettings.defaults(for: registry)
        if let value = number(document["fast_interval_sec"]),
           DaemonSettings.fastIntervalRange.contains(value) {
            settings.fastIntervalSec = value
        }
        if let value = number(document["slow_interval_sec"]),
           DaemonSettings.slowIntervalRange.contains(value) {
            settings.slowIntervalSec = value
        }
        if let raw = document["provider_timeouts"] as? [String: Any] {
            for (key, value) in raw {
                guard let provider = DaemonProvider.canonical(key),
                      let seconds = number(value),
                      DaemonSettings.timeoutRange.contains(seconds) else { continue }
                settings.timeouts[provider] = seconds
            }
        }
        if let raw = document["provider_retries"] as? [String: Any] {
            for (key, value) in raw {
                guard let provider = DaemonProvider.canonical(key),
                      let count = number(value), count == count.rounded(),
                      DaemonSettings.retryRange.contains(Int(count)) else { continue }
                settings.retries[provider] = Int(count)
            }
        }
        if let raw = document["provider_lanes"] as? [String: Any] {
            for (key, value) in raw {
                guard let provider = DaemonProvider.canonical(key),
                      let rawLane = value as? String else { continue }
                let lane = rawLane.trimmingCharacters(in: .whitespacesAndNewlines).lowercased()
                guard DaemonSettings.validLanes.contains(lane) else { continue }
                settings.providerLanes[provider] = lane
            }
        }
        return settings
    }

    private static func number(_ raw: Any?) -> Double? {
        guard let value = raw as? NSNumber, !(raw is Bool) else { return nil }
        let number = value.doubleValue
        return number.isFinite ? number : nil
    }

    /// Keep unknown provider keys from the existing document, overwrite the canonical ones.
    private static func merged(_ existing: Any?, canonical: [String: Any]) -> [String: Any] {
        var merged = existing as? [String: Any] ?? [:]
        for (key, value) in canonical {
            merged[key] = value
        }
        return merged
    }

    private func withLock<T>(_ body: () throws -> T) throws -> T {
        let directory = fileURL.deletingLastPathComponent()
        try FileManager.default.createDirectory(
            at: directory,
            withIntermediateDirectories: true,
            attributes: [.posixPermissions: 0o700]
        )
        let fd = open(lockURL.path, O_CREAT | O_RDWR, S_IRUSR | S_IWUSR)
        guard fd >= 0 else { throw posixError() }
        defer { close(fd) }
        _ = fchmod(fd, 0o600)
        guard flock(fd, LOCK_EX) == 0 else { throw posixError() }
        defer { _ = flock(fd, LOCK_UN) }
        return try body()
    }

    private func writeAtomically(_ data: Data) throws {
        let directory = fileURL.deletingLastPathComponent()
        var template = directory.appendingPathComponent(".daemon-config.XXXXXX").path.utf8CString
        let fd = template.withUnsafeMutableBufferPointer { mkstemp($0.baseAddress!) }
        guard fd >= 0 else { throw posixError() }
        let tempPath = template.withUnsafeBufferPointer { String(cString: $0.baseAddress!) }
        var closed = false
        do {
            guard fchmod(fd, 0o600) == 0 else { throw posixError() }
            let handle = FileHandle(fileDescriptor: fd, closeOnDealloc: false)
            try handle.write(contentsOf: data)
            try handle.synchronize()
            try handle.close()
            closed = true
            guard rename(tempPath, fileURL.path) == 0 else { throw posixError() }
        } catch {
            if !closed { close(fd) }
            _ = unlink(tempPath)
            throw error
        }
    }

    private func posixError() -> POSIXError {
        POSIXError(POSIXErrorCode(rawValue: errno) ?? .EIO)
    }
}
