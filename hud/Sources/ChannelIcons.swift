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

    var body: some View {
        if let channelID, let image = icons.image(for: channelID) {
            Image(decorative: image, scale: 1).resizable().scaledToFit()
                .opacity(isStale ? 0.55 : 1)
        } else {
            CapsuleMark(channelID: channelID.flatMap { icons.isDamaged($0) ? nil : $0 })
                .fill(Color.primary.opacity(isStale ? 0.55 : 0.82), style: FillStyle(eoFill: true))
        }
    }
}

// Small monochrome silhouettes on a 16 pt grid. Cutouts use even-odd fill.
enum CapsuleMark: String, Shape {
    case codex, claude = "agy-claude", gemini = "agy-gemini", kimi, workbuddy, minimax
    case bailian = "alibabatokenplan", other

    init(channelID: String?) {
        self = channelID.flatMap(Self.init(rawValue:)) ?? .other
    }

    func path(in rect: CGRect) -> Path {
        var p = Path()
        func point(_ x: CGFloat, _ y: CGFloat) -> CGPoint { CGPoint(x: x, y: y) }
        func turn(_ radians: CGFloat) -> CGAffineTransform {
            CGAffineTransform(translationX: 8, y: 8).rotated(by: radians).translatedBy(x: -8, y: -8)
        }
        switch self {
        case .codex:
            // Scalloped cloud and terminal prompt.
            p.move(to: point(3.5, 3.5))
            p.addCurve(to: point(9.8, 1.9), control1: point(4.3, 0.5), control2: point(7.7, 0.1))
            p.addCurve(to: point(14.1, 6.2), control1: point(12.6, 1.2), control2: point(14.8, 3.4))
            p.addCurve(to: point(12.5, 12.5), control1: point(15.9, 8.3), control2: point(15.5, 11.7))
            p.addCurve(to: point(6.2, 14.1), control1: point(11.7, 15.5), control2: point(8.3, 15.9))
            p.addCurve(to: point(1.9, 9.8), control1: point(3.4, 14.8), control2: point(1.2, 12.6))
            p.addCurve(to: point(3.5, 3.5), control1: point(0.1, 7.7), control2: point(0.5, 4.3))
            p.closeSubpath()
            p.addLines([point(5.1, 6), point(6.5, 8), point(5.1, 10)])
            p.addLines([point(8.6, 10), point(11, 10)])
            p = p.strokedPath(StrokeStyle(lineWidth: 1.45, lineCap: .round, lineJoin: .round))
        case .claude:
            var ray = Path()
            ray.addLines([point(7.4, 0.3), point(9.2, 0.7), point(8.6, 5.7), point(7.4, 5.7)])
            ray.closeSubpath()
            for i in 0..<12 { p.addPath(ray, transform: turn(CGFloat(i) * .pi / 6)) }
            p.addEllipse(in: CGRect(x: 5.7, y: 5.7, width: 4.6, height: 4.6))
        case .gemini:
            p.move(to: point(8, 0))
            p.addCurve(to: point(16, 8), control1: point(8.9, 5), control2: point(11, 7.1))
            p.addCurve(to: point(8, 16), control1: point(11, 8.9), control2: point(8.9, 11))
            p.addCurve(to: point(0, 8), control1: point(7.1, 11), control2: point(5, 8.9))
            p.addCurve(to: point(8, 0), control1: point(5, 7.1), control2: point(7.1, 5))
        case .kimi:
            p.addLines([point(2, 2), point(4.6, 2), point(4.6, 7.2), point(9.8, 2), point(13, 2),
                        point(7.1, 8), point(13.9, 13.9), point(10.2, 13.9), point(5.4, 9.7),
                        point(4.6, 10.5), point(4.6, 14), point(2, 14)])
            p.closeSubpath()
            p.addEllipse(in: CGRect(x: 13, y: 0, width: 3, height: 3))
            p = p.offsetBy(dx: -0.6, dy: 0.7)
        case .workbuddy:
            // Tilted cat mask with two eye cutouts.
            p.addLines([point(1.5, 9), point(1.4, 3), point(5.1, 5)])
            p.addQuadCurve(to: point(10.9, 5), control: point(8, 4))
            p.addLine(to: point(14.6, 3))
            p.addLine(to: point(14.5, 9))
            p.addCurve(to: point(1.5, 9), control1: point(14.5, 16), control2: point(1.5, 16))
            for x in [CGFloat(4.7), 9.4] {
                p.addRoundedRect(in: CGRect(x: x, y: 7.2, width: 1.9, height: 3.7),
                                 cornerSize: CGSize(width: 0.95, height: 0.95))
            }
            p = p.applying(turn(-0.28)).offsetBy(dx: 0.55, dy: 0)
        case .minimax:
            p.move(to: point(1, 10))
            p.addCurve(to: point(5.6, 8), control1: point(3.4, 10), control2: point(3.2, 1))
            p.addCurve(to: point(10.4, 8), control1: point(8.1, 16), control2: point(7.9, 0))
            p.addCurve(to: point(15, 6), control1: point(12.8, 15), control2: point(12.6, 6))
            p = p.applying(CGAffineTransform(a: 1, b: 0, c: 0, d: 1.5, tx: 0, ty: -4))
                .strokedPath(StrokeStyle(lineWidth: 2, lineCap: .round))
        case .bailian:
            // Alibaba Cloud brackets.
            var bracket = Path()
            bracket.addLines([point(5.9, 2.6), point(4.7, 4.6), point(2.3, 5), point(2.3, 11),
                              point(4.7, 11.4), point(5.9, 13.4), point(1.6, 13.4)])
            bracket.addQuadCurve(to: point(0, 11.8), control: point(0, 13.4))
            bracket.addLine(to: point(0, 4.2))
            bracket.addQuadCurve(to: point(1.6, 2.6), control: point(0, 2.6))
            bracket.closeSubpath()
            p.addPath(bracket)
            p.addPath(bracket, transform: turn(.pi))
            p.addRect(CGRect(x: 5, y: 7, width: 6, height: 2))
        case .other:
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
