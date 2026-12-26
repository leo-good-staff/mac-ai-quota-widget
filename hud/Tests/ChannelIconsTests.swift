import SwiftUI
import AppKit

@main
@MainActor
struct ChannelIconsTests {
    static func fixture(_ url: URL, _ format: NSBitmapImageRep.FileType, width: Int, height: Int) throws {
        let context = CGContext(data: nil, width: width, height: height, bitsPerComponent: 8,
                                bytesPerRow: 0, space: CGColorSpaceCreateDeviceRGB(),
                                bitmapInfo: CGImageAlphaInfo.premultipliedLast.rawValue)!
        context.setFillColor(width > height ? NSColor.systemPink.cgColor : NSColor.systemBlue.cgColor)
        context.fillEllipse(in: CGRect(x: 0, y: 0, width: width, height: height))
        let rep = NSBitmapImageRep(cgImage: context.makeImage()!)
        try rep.representation(using: format, properties: [:])!.write(to: url)
    }

    static func main() async throws {
        if CommandLine.arguments.count == 3 && CommandLine.arguments[1] == "--read-icons" {
            let fresh = ChannelIconStore(directory: URL(fileURLWithPath: CommandLine.arguments[2]))
            exit(fresh.image(for: "agy-claude")?.height == 64 && fresh.image(for: "agy-gemini")?.height == 32 ? 0 : 1)
        }
        NSApplication.shared.setActivationPolicy(.prohibited)
        var passed = 0
        func check(_ ok: Bool, _ name: String) {
            guard ok else { print("FAIL: \(name)"); exit(1) }
            passed += 1
        }
        let root = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        try FileManager.default.createDirectory(at: root, withIntermediateDirectories: true)
        defer { try? FileManager.default.removeItem(at: root) }

        let folder = root.appendingPathComponent("icons")
        let store = ChannelIconStore(directory: folder)
        let png = root.appendingPathComponent("original.png")
        let jpg = root.appendingPathComponent("original.jpg")
        try fixture(png, .png, width: 320, height: 160)
        try fixture(jpg, .jpeg, width: 200, height: 400)
        let gem = "agy-gemini", claude = "agy-claude"
        check(store.image(for: gem) == nil && !FileManager.default.fileExists(atPath: folder.path), "read-only defaults")
        func pixel(_ view: some View) -> NSColor {
            let content = view.frame(width: 32, height: 32).environment(\.colorScheme, .light)
            let pixels = NSBitmapImageRep(cgImage: ImageRenderer(content: content).cgImage!)
            return pixels.colorAt(x: 16, y: 16)!.usingColorSpace(.sRGB)!
        }
        func center(_ id: String, stale: Bool = false) -> NSColor {
            pixel(ChannelIcon(channelID: id, icons: store, isStale: stale,
                              defaultIcon: "M 0 0;L 16 0;L 16 16;L 0 16;Z"))
        }
        for id in ["codex", gem, "antigravity", claude, "kimi", "alibabatokenplan", "minimax", "workbuddy"] {
            let color = center(id)
            check(color.saturationComponent > 0.2 && color.alphaComponent > 0.99, "colored vector \(id)")
            check(abs(center(id, stale: true).alphaComponent - 0.55) < 0.02, "stale vector \(id)")
        }
        for id in ["north", "south", "plugin"] {
            for stale in [false, true] {
                let reference = pixel(Rectangle().fill(Color.primary.opacity(stale ? 0.55 : 0.82)))
                check(center(id, stale: stale) == reference, "neutral dynamic channel \(id)")
            }
        }
        try store.replace(gem, with: png)
        let custom = center(gem)
        check(custom.redComponent > 0.85 && custom.blueComponent < 0.6, "custom image overrides brand fill")
        let original = store.image(for: gem)
        check(original?.width == 64 && original?.height == 32, "bounded PNG, preserve aspect")
        check(store.image(for: claude) == nil, "same provider, independent channel")
        let files = try FileManager.default.contentsOfDirectory(at: folder, includingPropertiesForKeys: nil)
        check(files.count == 1, "one private copy")
        let bytes = try Data(contentsOf: files[0])
        check(!bytes.isEmpty && bytes.count < 65536 && bytes.range(of: Data(png.path.utf8)) == nil, "small, no source path")
        try store.replace(gem, with: nil)
        check(store.image(for: gem) === original, "picker cancel")

        func reject(_ url: URL, _ name: String) throws {
            do { try store.replace(gem, with: url); check(false, name) } catch {}
            let unchanged = try Data(contentsOf: files[0])
            check(store.image(for: gem) === original && bytes == unchanged, "preserve on \(name)")
        }
        let bad = root.appendingPathComponent("bad.png")
        try reject(bad, "missing")
        try reject(URL(string: "https://fixture.invalid/pic.png")!, "non-local")
        try Data("bad".utf8).write(to: bad)
        try reject(bad, "garbage")
        try Data(contentsOf: jpg).dropLast(120).write(to: bad)
        try reject(bad, "partial JPEG")
        try fixture(bad, .gif, width: 80, height: 40)
        try reject(bad, "disguised GIF")
        try fixture(bad, .png, width: 4097, height: 10)
        try reject(bad, "oversized dimensions")
        try Data(count: 5 * 1024 * 1024 + 1).write(to: bad)
        try reject(bad, "oversized file")

        try store.replace(claude, with: jpg)
        check(store.image(for: claude)?.width == 32 && store.image(for: claude)?.height == 64, "JPEG")
        try store.replace(gem, with: jpg)
        check(store.image(for: gem)?.height == 64, "replace")
        try store.replace(gem, with: png)
        let daemon = DaemonConfigStore(fileURL: root.appendingPathComponent("daemon.json"))
        let model = DaemonSettingsModel(store: daemon, snapshotURL: nil)
        let dynamic = DaemonProviderMeta.parseList(from: ["provider_registry": [
            ["id": "a", "display_name": "Same", "channel_ids": ["Other", "Other", "other"]],
            ["id": "b", "display_name": "Same", "channel_ids": ["third"]]
        ]])
        model.reload(registry: dynamic)
        check(model.providers.flatMap(\.iconChannels) == ["Other", "other", "third"], "dynamic, de-duplicated IDs")
        try store.replace("Other", with: jpg)
        try store.replace("other", with: png)
        model.reload(registry: [dynamic[1]])
        model.reload(registry: dynamic.reversed())
        let byKey = ChannelIconStore(directory: folder)
        check(model.providers.flatMap(\.iconChannels).map { byKey.image(for: $0)?.height } == [nil, 64, 32],
              "absent, reordered, duplicate display names, case-sensitive channel keys")
        model.reload(registry: DaemonProviderMeta.builtInDefaults)
        let view = DaemonSettingsView(model: model, icons: store, onBack: {}, onLayoutChange: {})
            .padding(.horizontal, 12).padding(.vertical, 10).frame(width: 356)
            .background(Color(nsColor: .windowBackgroundColor))
            .environment(\.accessibilityEnabled, true)
        let host = NSHostingView(rootView: view)
        let panel = NSPanel(contentRect: NSRect(origin: .zero, size: host.fittingSize),
                            styleMask: [.borderless, .nonactivatingPanel], backing: .buffered, defer: false)
        panel.contentView = host
        defer { panel.contentView = nil }
        for (mode, name) in [(NSAppearance.Name.aqua, "light"), (.darkAqua, "dark")] {
            panel.appearance = NSAppearance(named: mode)
            panel.setContentSize(host.fittingSize)
            try await Task.sleep(for: .milliseconds(120))
            host.layoutSubtreeIfNeeded()
            check(host.fittingSize.width == 356 && host.fittingSize.height <= 640, "settings fit \(name)")
            let labels = (host.accessibilityChildren() ?? []).compactMap { ($0 as AnyObject).accessibilityLabel?() }
            check(labels.contains("替换 agy-gemini 图标") && labels.contains("替换 agy-claude 图标"),
                  "separate controls \(name)")
            if let path = ProcessInfo.processInfo.environment["HUD_TEST_PREVIEW"],
               let image = host.bitmapImageRepForCachingDisplay(in: host.bounds) {
                host.cacheDisplay(in: host.bounds, to: image)
                try image.representation(using: .png, properties: [:])?.write(to: URL(fileURLWithPath: path + "settings-" + name + ".png"))
            }
        }
        check(!FileManager.default.fileExists(atPath: daemon.fileURL.path), "icon edits never save daemon settings")
        let blocked = root.appendingPathComponent("blocked")
        try FileManager.default.moveItem(at: folder, to: blocked)
        try bytes.write(to: folder)
        do { try store.replace(gem, with: jpg); check(false, "write should fail") } catch {}
        check(store.image(for: gem)?.height == 32, "failed write leaves cache intact")
        try FileManager.default.removeItem(at: folder)
        try FileManager.default.moveItem(at: blocked, to: folder)
        try FileManager.default.removeItem(at: jpg)
        try FileManager.default.removeItem(at: png)
        let reader = Process()
        reader.executableURL = Bundle.main.executableURL
        reader.arguments = ["--read-icons", folder.path]
        try reader.run()
        reader.waitUntilExit()
        check(reader.terminationStatus == 0, "new process reads thumbnails without originals")
        let reloaded = ChannelIconStore(directory: folder)
        check(reloaded.image(for: claude)?.height == 64 && reloaded.image(for: gem)?.height == 32,
              "reordered lookup on restart without originals")
        try reloaded.reset(gem)
        let reset = ChannelIconStore(directory: folder)
        check(reset.image(for: gem) == nil && reset.image(for: claude)?.height == 64, "reset only Gemini")
        try Data("bad".utf8).write(to: files[0])
        let broken = ChannelIconStore(directory: folder)
        check(broken.image(for: gem) == nil && broken.isDamaged(gem) && broken.image(for: claude) != nil, "broken copy isolated")
        print("ChannelIconsTests passed: \(passed)")
    }
}
