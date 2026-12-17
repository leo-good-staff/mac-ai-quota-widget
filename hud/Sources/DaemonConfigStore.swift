import Foundation
import Darwin

enum DaemonProvider: String, CaseIterable, Identifiable {
    case codex
    case antigravity
    case kimi
    case alibabatokenplan
    case minimax
    case workbuddy

    var id: String { rawValue }

    var displayName: String {
        switch self {
        case .codex: return "Codex"
        case .antigravity: return "Antigravity"
        case .kimi: return "Kimi"
        case .alibabatokenplan: return "百炼"
        case .minimax: return "MiniMax"
        case .workbuddy: return "WorkBuddy"
        }
    }

    static let aliases: [String: DaemonProvider] = [
        "codex": .codex,
        "antigravity": .antigravity,
        "agy": .antigravity,
        "agy-gemini": .antigravity,
        "agy-claude": .antigravity,
        "kimi": .kimi,
        "kimi-code": .kimi,
        "alibabatokenplan": .alibabatokenplan,
        "bailian": .alibabatokenplan,
        "minimax": .minimax,
        "workbuddy": .workbuddy,
        "codebuddy": .workbuddy
    ]

    static func canonical(_ raw: String) -> DaemonProvider? {
        aliases[raw.trimmingCharacters(in: .whitespacesAndNewlines).lowercased()]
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

    static let defaultTimeouts: [DaemonProvider: Double] = [
        .codex: 15, .antigravity: 45, .kimi: 15, .alibabatokenplan: 30, .minimax: 15, .workbuddy: 15
    ]
    static let defaultRetries: [DaemonProvider: Int] = [
        .codex: 0, .antigravity: 1, .kimi: 0, .alibabatokenplan: 0, .minimax: 0, .workbuddy: 0
    ]

    var fastIntervalSec: Double = DaemonSettings.defaultFastIntervalSec
    var slowIntervalSec: Double = DaemonSettings.defaultSlowIntervalSec
    var timeouts: [DaemonProvider: Double] = DaemonSettings.defaultTimeouts
    var retries: [DaemonProvider: Int] = DaemonSettings.defaultRetries

    static var defaults: DaemonSettings { DaemonSettings() }

    func validated() throws -> DaemonSettings {
        var result = self
        guard result.fastIntervalSec.isFinite,
              DaemonSettings.fastIntervalRange.contains(result.fastIntervalSec) else {
            throw DaemonConfigError.invalid("快通道周期须在 60 到 3600 秒之间。")
        }
        guard result.slowIntervalSec.isFinite,
              DaemonSettings.slowIntervalRange.contains(result.slowIntervalSec) else {
            throw DaemonConfigError.invalid("慢通道周期须在 60 到 7200 秒之间。")
        }
        for provider in DaemonProvider.allCases {
            let timeout = result.timeouts[provider] ?? DaemonSettings.defaultTimeouts[provider]!
            guard timeout.isFinite, DaemonSettings.timeoutRange.contains(timeout) else {
                throw DaemonConfigError.invalid("\(provider.displayName) 超时须在 5 到 180 秒之间。")
            }
            result.timeouts[provider] = timeout
            let retry = result.retries[provider] ?? DaemonSettings.defaultRetries[provider]!
            guard DaemonSettings.retryRange.contains(retry) else {
                throw DaemonConfigError.invalid("\(provider.displayName) 重试次数须在 0 到 3 次之间。")
            }
            result.retries[provider] = retry
        }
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

    static var defaultURL: URL {
        FileManager.default.homeDirectoryForCurrentUser
            .appendingPathComponent(".config/ai-quota-hud/\(fileName)")
    }

    let fileURL: URL

    init(fileURL: URL = DaemonConfigStore.defaultURL) {
        self.fileURL = fileURL
    }

    var lockURL: URL {
        fileURL.deletingLastPathComponent().appendingPathComponent(DaemonConfigStore.lockFileName)
    }

    func load() throws -> DaemonSettings {
        let document = try readDocument()
        return Self.settings(from: document)
    }

    @discardableResult
    func save(_ settings: DaemonSettings) throws -> DaemonSettings {
        let validated = try settings.validated()
        try withLock {
            var document = try readDocument()
            document["version"] = DaemonSettings.schemaVersion
            document["fast_interval_sec"] = validated.fastIntervalSec
            document["slow_interval_sec"] = validated.slowIntervalSec
            document["provider_timeouts"] = Self.merged(
                document["provider_timeouts"],
                canonical: validated.timeouts.reduce(into: [String: Any]()) { $0[$1.key.rawValue] = $1.value }
            )
            document["provider_retries"] = Self.merged(
                document["provider_retries"],
                canonical: validated.retries.reduce(into: [String: Any]()) { $0[$1.key.rawValue] = $1.value }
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
    func reset() throws -> DaemonSettings {
        try save(DaemonSettings.defaults)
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

    private static func settings(from document: [String: Any]) -> DaemonSettings {
        var settings = DaemonSettings.defaults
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
