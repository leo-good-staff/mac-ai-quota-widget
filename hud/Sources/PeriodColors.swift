import SwiftUI
import AppKit

/// Quantize once at the NSColorWell boundary. Equality also suppresses repeated drag events.
struct PeriodRGB: Equatable {
    private let value: UInt32

    init?(hex: String) {
        guard hex.utf8.count == 7, hex.first == "#", hex.dropFirst().allSatisfy(\.isHexDigit),
              let value = UInt32(hex.dropFirst(), radix: 16) else { return nil }
        self.value = value
    }

    init?(_ color: NSColor) {
        guard let rgb = color.usingColorSpace(.sRGB) else { return nil }
        func byte(_ c: CGFloat) -> UInt32 { UInt32((min(1, max(0, c)) * 255).rounded()) }
        value = byte(rgb.redComponent) << 16 | byte(rgb.greenComponent) << 8 | byte(rgb.blueComponent)
    }

    var hex: String { String(format: "#%06X", value) }
    var color: Color {
        Color(.sRGB, red: Double(value >> 16) / 255, green: Double(value >> 8 & 255) / 255,
              blue: Double(value & 255) / 255)
    }
}

final class PeriodColorStore: ObservableObject {
    typealias Meta = DaemonProviderMeta
    private let fileURL: URL
    private static let limit = 64 * 1024
    private(set) var isDamaged = false

    private struct Palette: Equatable {
        var periods: [String: PeriodRGB] = [:]
        var channels: [String: [String: PeriodRGB]] = [:]
    }
    @Published private var palette = Palette()
    var hasAnyCustomization: Bool { !palette.periods.isEmpty || !palette.channels.isEmpty }
    var channelCount: Int { palette.channels.count }

    init(fileURL: URL = URL.applicationSupportDirectory.appending(path: "AIQuotaHUD/period-colors.json")) {
        self.fileURL = fileURL
        do { palette = try Self.read(fileURL) }
        catch { isDamaged = true }
    }

    static func periodKey(periodID: String?, label: String) -> String {
        periodID ?? ["月": "month", "周": "week", "日": "day"][label] ?? label
    }

    static func adaptive(light: UInt32, dark: UInt32) -> Color {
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

    private static let month = adaptive(light: 0x7031AD, dark: 0xD5ADFF)
    private static let week = adaptive(light: 0x1255AB, dark: 0x83BDFF)
    private static let day = adaptive(light: 0x006A75, dark: 0x60E4E9)
    private static let hours = adaptive(light: 0xA02E76, dark: 0xFFA9D9)

    static func builtInColor(forKey key: String) -> Color {
        switch key {
        case "month": return month
        case "week": return week
        case "day": return day
        default: return key.hasSuffix("h") && Int(key.dropLast()) != nil ? hours : .secondary
        }
    }

    func overrides(_ channelID: String) -> [String: PeriodRGB] { palette.channels[channelID] ?? [:] }

    func customColor(channelID: String?, key: String) -> PeriodRGB? {
        channelID.flatMap { palette.channels[$0]?[key] } ?? palette.periods[key]
    }

    func color(channelID: String?, periodID: String?, label: String) -> Color {
        let key = Self.periodKey(periodID: periodID, label: label)
        return customColor(channelID: channelID, key: key)?.color ?? Self.builtInColor(forKey: key)
    }

    static func declaredPeriods(in providers: [Meta]) -> [Meta.Period] {
        let declared = providers.flatMap(\.channels).flatMap(\.periods)
        let periods = declared.isEmpty ? Meta.builtInDefaults.flatMap(\.channels).flatMap(\.periods) : declared
        var seen = Set<String>()
        return periods.filter { seen.insert($0.id).inserted }
    }

    static func declaredPeriods(for channelID: String, in provider: Meta) -> [Meta.Period] {
        if let channel = provider.channels.first(where: { $0.id == channelID }) { return channel.periods }
        return Meta.builtInDefaults.flatMap(\.channels).first { $0.id == channelID }?.periods ?? []
    }

    func setGlobalColor(_ rgb: PeriodRGB, periodID: String) throws {
        try edit { $0.periods[periodID] = rgb }
    }

    func setChannelColor(_ rgb: PeriodRGB, channelID: String, periodID: String) throws {
        try edit { $0.channels[channelID, default: [:]][periodID] = rgb }
    }

    func resetGlobalColor(periodID: String) throws {
        try edit { $0.periods[periodID] = nil }
    }

    func resetChannelColor(channelID: String, periodID: String) throws {
        try edit { $0.channels[channelID]?[periodID] = nil }
    }

    func resetChannel(_ channelID: String) throws {
        try edit { $0.channels[channelID] = nil }
    }

    func resetAll() throws {
        guard unlink(fileURL.path) == 0 || errno == ENOENT else { throw CocoaError(.fileWriteUnknown) }
        isDamaged = false
        palette = Palette()
    }

    private func edit(_ change: (inout Palette) -> Void) throws {
        guard !isDamaged else { throw CocoaError(.fileReadCorruptFile) }
        var next = palette
        change(&next)
        next.channels = next.channels.filter { !$0.value.isEmpty }
        guard next != palette else { return }
        if next == Palette() { return try resetAll() }
        let object: [String: Any] = ["version": 1, "periods": next.periods.mapValues(\.hex),
                                     "channels": next.channels.mapValues { $0.mapValues(\.hex) }]
        let data = try JSONSerialization.data(withJSONObject: object)
        guard data.count <= Self.limit else { throw CocoaError(.fileWriteOutOfSpace) }
        try replace(with: data)
        palette = next
    }

    private static func read(_ url: URL) throws -> Palette {
        let invalid = CocoaError(.fileReadCorruptFile)
        let fd = open(url.path, O_RDONLY | O_NOFOLLOW | O_NONBLOCK | O_CLOEXEC)
        if fd < 0 && errno == ENOENT { return Palette() }
        guard fd >= 0 else { throw invalid }
        let handle = FileHandle(fileDescriptor: fd, closeOnDealloc: true)
        defer { try? handle.close() }
        var info = stat()
        guard fstat(fd, &info) == 0, info.st_mode & S_IFMT == S_IFREG, info.st_size <= limit,
              let data = try handle.read(upToCount: limit + 1), data.count == info.st_size,
              let root = try JSONSerialization.jsonObject(with: data) as? [String: Any],
              let version = root["version"] as? NSNumber, CFGetTypeID(version) != CFBooleanGetTypeID(),
              !CFNumberIsFloatType(version), version == 1,
              let periods = (root["periods"] ?? [:]) as? [String: Any],
              let channels = (root["channels"] ?? [:]) as? [String: Any] else { throw invalid }
        func decode(_ values: [String: Any]) -> [String: PeriodRGB] {
            values.compactMapValues { ($0 as? String).flatMap(PeriodRGB.init(hex:)) }
        }
        return Palette(periods: decode(periods), channels: channels.compactMapValues {
            guard let entries = $0 as? [String: Any] else { return nil }
            let valid = decode(entries)
            return valid.isEmpty ? nil : valid
        })
    }

    // Same-directory replacement, without forcing a disk flush for every drag sample.
    private func replace(with data: Data) throws {
        let directory = fileURL.deletingLastPathComponent()
        try FileManager.default.createDirectory(at: directory, withIntermediateDirectories: true,
                                                attributes: [.posixPermissions: 0o700])
        var template = directory.appendingPathComponent(".period-colors.XXXXXX").path.utf8CString
        let fd = template.withUnsafeMutableBufferPointer { mkstemp($0.baseAddress!) }
        guard fd >= 0 else { throw CocoaError(.fileWriteUnknown) }
        let path = template.withUnsafeBufferPointer { String(cString: $0.baseAddress!) }
        defer { _ = unlink(path) }
        let handle = FileHandle(fileDescriptor: fd, closeOnDealloc: true)
        guard fchmod(fd, 0o600) == 0 else { throw CocoaError(.fileWriteNoPermission) }
        try handle.write(contentsOf: data)
        try handle.close()
        guard rename(path, fileURL.path) == 0 else { throw CocoaError(.fileWriteUnknown) }
    }
}
