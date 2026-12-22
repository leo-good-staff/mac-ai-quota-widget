import Foundation
import CoreFoundation
import Darwin

enum DaemonProvider {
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

    static func canonical(_ raw: String, registry: [DaemonProviderMeta] = DaemonProviderMeta.builtInDefaults) -> String? {
        let cleaned = raw.trimmingCharacters(in: .whitespacesAndNewlines).lowercased()
        return isValidID(cleaned) ? DaemonProviderMeta.canonical(cleaned, in: registry) : nil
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

struct PollingLane: Identifiable, Equatable {
    let id: String
    var name: String
    var intervalSec: Double

    var minutes: Int { Int((intervalSec / 60).rounded()) }
    static func normalized(_ raw: String) -> String {
        raw.trimmingCharacters(in: .whitespacesAndNewlines)
            .folding(options: .caseInsensitive, locale: nil).lowercased()
    }

    static func validName(_ name: String) -> Bool {
        (1...24).contains(name.unicodeScalars.count) && name.unicodeScalars.allSatisfy {
            switch $0.properties.generalCategory {
            case .control, .format, .unassigned, .privateUse, .surrogate,
                 .lineSeparator, .paragraphSeparator, .spaceSeparator: return $0 == " "
            default: return true
            }
        }
    }
}

struct DaemonSettings: Equatable {
    static let schemaVersion = 1
    static let intervalRange: ClosedRange<Double> = 60...7200
    static let initialLanes = [PollingLane(id: "fast", name: "快通道", intervalSec: 300),
                               PollingLane(id: "slow", name: "慢通道", intervalSec: 600)]
    static let timeoutRange: ClosedRange<Double> = 5...180
    static let retryRange: ClosedRange<Int> = 0...3

    static let defaultTimeouts: [String: Double] = Dictionary(
        uniqueKeysWithValues: DaemonProviderMeta.builtInDefaults.map { ($0.id, $0.defaultTimeout) }
    )
    static let defaultRetries: [String: Int] = Dictionary(
        uniqueKeysWithValues: DaemonProviderMeta.builtInDefaults.map { ($0.id, $0.defaultRetries) }
    )
    static let defaultLanes: [String: String] = Dictionary(
        uniqueKeysWithValues: DaemonProviderMeta.builtInDefaults.map { ($0.id, $0.defaultLane) }
    )

    var pollingLanes = DaemonSettings.initialLanes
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
            lanes[meta.id] = meta.defaultLane
        }
        return DaemonSettings(
            timeouts: timeouts,
            retries: retries,
            providerLanes: lanes
        )
    }

    func resolve(_ preferred: String) -> String {
        if pollingLanes.contains(where: { $0.id == preferred }) { return preferred }
        return pollingLanes.contains(where: { $0.id == "fast" }) ? "fast" : pollingLanes[0].id
    }

    func validated(for registry: [DaemonProviderMeta] = DaemonProviderMeta.builtInDefaults) throws -> DaemonSettings {
        var result = self
        let ids = Set(pollingLanes.map(\.id))
        guard !ids.isEmpty, ids.count == pollingLanes.count, pollingLanes.allSatisfy({
            DaemonProvider.isValidID($0.id) && PollingLane.validName($0.name)
                && Self.intervalRange.contains($0.intervalSec)
        }) else { throw DaemonConfigError.invalid("请检查通道名称和间隔（1–120 分钟）。") }

        let active = registry.isEmpty ? DaemonProviderMeta.builtInDefaults : registry
        let names = Dictionary(uniqueKeysWithValues: active.map { ($0.id, $0.displayName) })

        var normalizedTimeouts: [String: Double] = [:]
        for (rawKey, timeout) in result.timeouts {
            guard let key = DaemonProvider.canonical(rawKey, registry: active) else {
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
            guard let key = DaemonProvider.canonical(rawKey, registry: active) else {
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
            guard let key = DaemonProvider.canonical(rawKey, registry: active) else {
                throw DaemonConfigError.invalid("无效的渠道 ID：\(rawKey)")
            }
            let lane = PollingLane.normalized(rawLane)
            let label = names[key] ?? key.capitalized
            guard ids.contains(lane) else {
                throw DaemonConfigError.invalid("\(label) 目标通道已不存在，请重新打开设置。")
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
                normalizedLanes[meta.id] = resolve(meta.defaultLane)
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

    func load(registry: [DaemonProviderMeta] = DaemonProviderMeta.builtInDefaults) throws -> DaemonSettings {
        let document = try readDocument()
        return Self.settings(from: document, registry: registry)
    }

    @discardableResult
    func save(
        _ settings: DaemonSettings,
        registry: [DaemonProviderMeta] = DaemonProviderMeta.builtInDefaults,
        baseline: DaemonSettings? = nil,
        reassignments: [String: String] = [:],
        reset: Bool = false
    ) throws -> DaemonSettings {
        try withLock {
            var document = try readDocument()
            let latest = Self.settings(from: document, registry: registry)
            let base = baseline ?? .defaults(for: registry)
            let conflict = DaemonConfigError.invalid("采集通道已变化，请重新打开设置后确认。")
            var result = reset ? settings : latest
            if !reset {
                if settings.pollingLanes != base.pollingLanes {
                    guard latest.pollingLanes == base.pollingLanes else { throw conflict }
                    result.pollingLanes = settings.pollingLanes
                }
                func changes<T: Equatable>(_ draft: [String:T], _ original: [String:T]) -> [String:T] {
                    draft.filter { original[$0.key] != $0.value }
                }
                result.timeouts.merge(changes(settings.timeouts, base.timeouts)) { _, new in new }
                result.retries.merge(changes(settings.retries, base.retries)) { _, new in new }
                result.providerLanes = result.providerLanes.mapValues { reassignments[$0] ?? $0 }
                // Automatic moves follow the latest membership. Only a separate, explicit
                // selection overrides a concurrent move out of the deleted lane.
                let movedBase = base.providerLanes.mapValues { reassignments[$0] ?? $0 }
                result.providerLanes.merge(changes(settings.providerLanes, movedBase)) { _, new in new }
            }
            result = try result.validated(for: registry)
            let known = Set(registry.map(\.id))
            let ids = Set(result.pollingLanes.map(\.id))
            let oldRows = Dictionary(uniqueKeysWithValues: Self.readRows(document).map { ($0.0.id, $0.1) })
            document["version"] = DaemonSettings.schemaVersion
            document["polling_lanes"] = result.pollingLanes.map { lane in
                var row = oldRows[lane.id] ?? [:]
                row["id"] = lane.id
                row["name"] = lane.name
                row["interval_sec"] = lane.intervalSec
                return row
            }
            for key in ["fast", "slow"] {
                document[key + "_interval_sec"] = result.pollingLanes.first { $0.id == key }?.intervalSec
            }

            // Keep the exact original spelling and payload for unregistered providers.
            func merge<T>(_ field: String, _ values: [String:T]) throws {
                let raw = document[field] as? [String:Any] ?? [:]
                var merged = raw.filter {
                    !known.contains(DaemonProvider.canonical($0.key, registry: registry) ?? "")
                }
                if field == "provider_lanes" {
                    for (key, value) in merged {
                        let id = PollingLane.normalized(value as? String ?? "")
                        if reset {
                            merged[key] = ids.contains(id) ? id : result.resolve("fast")
                        } else if let target = reassignments[id] {
                            guard ids.contains(target) else { throw conflict }
                            merged[key] = target
                        } else if !ids.contains(id), latest.pollingLanes.contains(where: { $0.id == id }) {
                            throw conflict
                        }
                    }
                }
                for (key, value) in values where known.contains(key) { merged[key] = value }
                document[field] = merged
            }
            try merge("provider_timeouts", result.timeouts)
            try merge("provider_retries", result.retries)
            try merge("provider_lanes", result.providerLanes)
            let data = try JSONSerialization.data(withJSONObject: document, options: [.prettyPrinted, .sortedKeys])
            try writeAtomically(data)
            return Self.settings(from: document, registry: registry)
        }
    }

    @discardableResult
    func reset(registry: [DaemonProviderMeta] = DaemonProviderMeta.builtInDefaults) throws -> DaemonSettings {
        try save(DaemonSettings.defaults(for: registry), registry: registry, reset: true)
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

    private static func readRows(_ document: [String:Any]) -> [(PollingLane, [String:Any])] {
        var seen = Set<String>()
        return (document["polling_lanes"] as? [Any] ?? []).compactMap { value in
            guard let row = value as? [String:Any], let rawID = row["id"] as? String,
                  let name = (row["name"] as? String)?.trimmingCharacters(in: .whitespacesAndNewlines),
                  PollingLane.validName(name), let interval = number(row["interval_sec"]),
                  DaemonSettings.intervalRange.contains(interval) else { return nil }
            let id = PollingLane.normalized(rawID)
            guard DaemonProvider.isValidID(id), seen.insert(id).inserted else { return nil }
            return (PollingLane(id: id, name: name, intervalSec: interval), row)
        }
    }

    private static func settings(
        from document: [String: Any],
        registry: [DaemonProviderMeta]
    ) -> DaemonSettings {
        var settings = DaemonSettings.defaults(for: registry)
        let rows = readRows(document)
        if rows.isEmpty {
            for (index, lane) in settings.pollingLanes.enumerated() {
                if let sec = number(document[lane.id + "_interval_sec"]), DaemonSettings.intervalRange.contains(sec) {
                    settings.pollingLanes[index].intervalSec = sec
                }
            }
        } else {
            settings.pollingLanes = rows.map(\.0)
        }
        let ids = Set(settings.pollingLanes.map(\.id))
        settings.providerLanes = settings.providerLanes.mapValues { settings.resolve($0) }
        let known = Set(registry.map(\.id))
        func aliasesFirst(_ raw: [String:Any]) -> [(key: String, value: Any)] {
            raw.sorted { !known.contains($0.key) && known.contains($1.key) }
        }
        if let raw = document["provider_timeouts"] as? [String: Any] {
            for (key, value) in aliasesFirst(raw) {
                guard let provider = DaemonProvider.canonical(key, registry: registry),
                      let seconds = number(value),
                      DaemonSettings.timeoutRange.contains(seconds) else { continue }
                settings.timeouts[provider] = seconds
            }
        }
        if let raw = document["provider_retries"] as? [String: Any] {
            for (key, value) in aliasesFirst(raw) {
                guard let provider = DaemonProvider.canonical(key, registry: registry),
                      let count = number(value), count == count.rounded(),
                      (0...3).contains(count) else { continue }
                settings.retries[provider] = Int(count)
            }
        }
        if let raw = document["provider_lanes"] as? [String: Any] {
            for (key, value) in aliasesFirst(raw) {
                guard let provider = DaemonProvider.canonical(key, registry: registry),
                      let rawLane = value as? String else { continue }
                let lane = PollingLane.normalized(rawLane)
                guard ids.contains(lane) else { continue }
                settings.providerLanes[provider] = lane
            }
        }
        return settings
    }

    private static func number(_ raw: Any?) -> Double? {
        guard let value = raw as? NSNumber, CFGetTypeID(value) != CFBooleanGetTypeID() else { return nil }
        let number = value.doubleValue
        return number.isFinite ? number : nil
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
