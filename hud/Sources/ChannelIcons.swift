import AppKit
import Combine
import SwiftUI
import ImageIO
import UniformTypeIdentifiers

/// Display preferences only. Channel IDs are the exact snapshot keys, never provider aliases.
@MainActor
final class ChannelIconStore: ObservableObject {
    nonisolated let objectWillChange = ObservableObjectPublisher()
    private let directory: URL
    private enum Entry {
        case builtIn, custom(CGImage), damaged
    }
    private var cache: [String: Entry] = [:]

    init(directory: URL = URL.applicationSupportDirectory.appending(path: "AIQuotaHUD/ChannelIcons",
                                                                    directoryHint: .isDirectory)) {
        self.directory = directory
    }

    private func file(_ id: String) throws -> URL {
        // Hex also keeps case-distinct keys separate on case-insensitive volumes.
        guard (1...120).contains(id.utf8.count) else { throw CocoaError(.fileWriteInvalidFileName) }
        let key = id.utf8.map { String(format: "%02x", $0) }.joined()
        return directory.appendingPathComponent(key + ".png")
    }

    private func entry(_ id: String) -> Entry {
        if let cached = cache[id] { return cached }
        guard let url = try? file(id), FileManager.default.fileExists(atPath: url.path) else {
            cache[id] = .builtIn
            return .builtIn
        }
        let result = (try? Self.thumbnail(url, stored: true)).map(Entry.custom) ?? .damaged
        cache[id] = result
        return result
    }

    func image(for id: String) -> CGImage? {
        if case .custom(let image) = entry(id) { return image }
        return nil
    }

    func isDamaged(_ id: String) -> Bool {
        if case .damaged = entry(id) { return true }
        return false
    }

    func replace(_ id: String, with selection: URL?) throws {
        guard let selection else { return } // cancelled
        let url = try file(id)
        let image = try Self.thumbnail(selection)
        guard let data = NSBitmapImageRep(cgImage: image).representation(using: .png, properties: [:]),
              data.count <= 65536 else { throw CocoaError(.fileWriteUnknown) }
        try FileManager.default.createDirectory(at: directory, withIntermediateDirectories: true,
                                                attributes: [.posixPermissions: 0o700])
        try data.write(to: url, options: .atomic)
        objectWillChange.send()
        cache[id] = .custom(image)
    }

    func reset(_ id: String) throws {
        let url = try file(id)
        guard unlink(url.path) == 0 || errno == ENOENT else { throw CocoaError(.fileWriteUnknown) }
        objectWillChange.send()
        cache[id] = .builtIn
    }

    private static func thumbnail(_ url: URL, stored: Bool = false) throws -> CGImage {
        let limit = stored ? 65536 : 5 * 1024 * 1024
        let dimension = stored ? 64 : 4096
        let invalid = CocoaError(.fileReadCorruptFile)
        guard url.isFileURL, url.host?.isEmpty != false else { throw invalid }
        let info = try url.resourceValues(forKeys: [.isRegularFileKey, .fileSizeKey, .volumeIsLocalKey, .isUbiquitousItemKey])
        guard info.isRegularFile == true, info.volumeIsLocal == true, info.isUbiquitousItem != true,
              let length = info.fileSize, (1...limit).contains(length) else { throw invalid }

        let handle = try FileHandle(forReadingFrom: url)
        defer { try? handle.close() }
        guard let data = try handle.read(upToCount: limit + 1), data.count == length,
              let source = CGImageSourceCreateWithData(data as CFData, nil),
              let type = CGImageSourceGetType(source) as String?,
              type == UTType.png.identifier || (!stored && type == UTType.jpeg.identifier),
              CGImageSourceGetCount(source) == 1,
              let properties = CGImageSourceCopyPropertiesAtIndex(source, 0, nil) as? [CFString: Any],
              let width = properties[kCGImagePropertyPixelWidth] as? Int, (1...dimension).contains(width),
              let height = properties[kCGImagePropertyPixelHeight] as? Int, (1...dimension).contains(height),
              let image = CGImageSourceCreateThumbnailAtIndex(source, 0, [
                kCGImageSourceCreateThumbnailFromImageAlways: true,
                kCGImageSourceCreateThumbnailWithTransform: true,
                kCGImageSourceThumbnailMaxPixelSize: 64,
                kCGImageSourceShouldCacheImmediately: true
              ] as CFDictionary),
              CGImageSourceGetStatusAtIndex(source, 0) == .statusComplete else { throw invalid }
        return image
    }
}

struct ChannelIcon: View {
    let channelID: String?
    @ObservedObject var icons: ChannelIconStore
    var isStale = false
    var defaultIcon: String? = nil
    var size: CGFloat? = nil

    private static let brandColors: [String: [Color]] = [
        "codex": ["#10A37F", "#0D8A6A"],
        "agy-gemini": ["#4285F4", "#9B72CB", "#D96570"],
        "agy-claude": ["#D97757"],
        "kimi": ["#2563EB", "#06B6D4"],
        "alibabatokenplan": ["#6366F1", "#8B5CF6"],
        "minimax": ["#FF4D6D", "#FF758F"],
        "workbuddy": ["#10B981", "#0EA5E9"]
    ].mapValues { $0.compactMap { PeriodRGB(hex: $0)?.color } }

    var body: some View {
        artwork.frame(width: size, height: size)
    }

    @ViewBuilder private var artwork: some View {
        if let channelID, let image = icons.image(for: channelID) {
            Image(decorative: image, scale: 1).resizable().scaledToFit()
                .opacity(isStale ? 0.55 : 1)
        } else {
            let id = channelID == "antigravity" ? "agy-gemini" : channelID
            let mark = CapsuleMark(channelID: id, icon: defaultIcon)
            let style = FillStyle(eoFill: true)
            if let id, let colors = Self.brandColors[id] {
                // Standalone marks specify their size. In quota rings keep the saturated
                // vector inside the central disc, visually distinct from the period arcs.
                let side = size ?? 8
                mark.fill(LinearGradient(colors: colors, startPoint: .topLeading, endPoint: .bottomTrailing),
                          style: style)
                    .frame(width: side, height: side)
                    .opacity(isStale ? 0.55 : 1)
            } else {
                mark.fill(Color.primary.opacity(isStale ? 0.55 : 0.82), style: style)
            }
        }
    }
}

// Fixed 16pt grid, even-odd fill. No SVG, URLs, resource names or file paths.
struct CapsuleMark: Shape, Equatable {
    private let mark: Path?
    static let other = CapsuleMark(channelID: nil)

    init(channelID: String?, icon: String? = nil) {
        let data = icon ?? DaemonProviderMeta.builtInDefaults.lazy.flatMap(\.channels)
            .first { $0.id == channelID }?.icon
        mark = data.flatMap(Self.parse)
    }

    private static func parse(_ data: String) -> Path? {
        guard data.utf8.count <= 4096, data.hasPrefix("M ") else { return nil }
        let commands = data.split(separator: ";", omittingEmptySubsequences: false)
        guard (2...128).contains(commands.count) else { return nil }
        var result = Path()
        for command in commands {
            let parts = command.split(separator: " ")
            guard let op = parts.first else { return nil }
            let nums = parts.dropFirst().compactMap { Double($0) }
            guard nums.count == parts.count - 1, nums.allSatisfy({ (-2...18).contains($0) }) else { return nil }
            func point(_ i: Int) -> CGPoint { CGPoint(x: nums[i], y: nums[i+1]) }
            switch (op, nums.count) {
            case ("M", 2): result.move(to: point(0))
            case ("L", 2): result.addLine(to: point(0))
            case ("Q", 4): result.addQuadCurve(to: point(2), control: point(0))
            case ("C", 6): result.addCurve(to: point(4), control1: point(0), control2: point(2))
            case ("Z", 0): result.closeSubpath()
            default: return nil
            }
        }
        let box = CGRect(x: 0, y: 0, width: 16, height: 16)
        return !result.boundingRect.isEmpty && box.contains(result.boundingRect) ? result : nil
    }

    func path(in rect: CGRect) -> Path {
        var p = mark ?? Path()
        if mark == nil {
            for x in [CGFloat(2), 9] {
                for y in [CGFloat(2), 9] {
                    p.addRoundedRect(in: CGRect(x: x, y: y, width: 5, height: 5),
                                     cornerSize: CGSize(width: 1.5, height: 1.5))
                }
            }
        }
        return p.applying(CGAffineTransform(translationX: rect.minX, y: rect.minY)
            .scaledBy(x: rect.width / 16, y: rect.height / 16))
    }
}
