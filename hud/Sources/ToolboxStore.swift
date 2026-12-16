import Foundation
import AppKit

enum WebToolSize: String, Codable, CaseIterable, Equatable {
    case compact
    case standard
    case wide

    var label: String {
        switch self {
        case .compact: return "紧凑"
        case .standard: return "标准"
        case .wide: return "宽屏"
        }
    }

    var width: CGFloat {
        switch self {
        case .compact: return 380
        case .standard: return 520
        case .wide: return 720
        }
    }

    var height: CGFloat {
        switch self {
        case .compact: return 520
        case .standard: return 640
        case .wide: return 680
        }
    }

    var cgSize: CGSize {
        CGSize(width: width, height: height)
    }

    var pickerLabel: String {
        "\(label) \(Int(width))"
    }

    var next: WebToolSize {
        switch self {
        case .compact: return .standard
        case .standard: return .wide
        case .wide: return .compact
        }
    }
}

enum ToolRuntimeKind: String, Codable, CaseIterable, Equatable {
    case webURL = "web_url", webBundle = "web_bundle", command

    var label: String {
        switch self {
        case .webURL: return "网页"
        case .webBundle: return "本地 HTML"
        case .command: return "脚本卡片"
        }
    }
}

enum ResolvedToolIcon: Equatable {
    case symbol(String), emoji(String), imageFile(URL)
}

enum ToolIconResolver {
    static let presets: [(symbol: String, title: String)] = [
        ("iphone", "手机"), ("cpu", "处理器"), ("terminal", "终端"), ("printer", "打印机"),
        ("globe", "网页"), ("folder", "文件夹"), ("key.fill", "钥匙"), ("bolt.fill", "闪电"),
        ("wrench.and.screwdriver", "工具"), ("server.rack", "服务器"), ("doc.text", "文档"),
        ("clock", "时钟"), ("sparkles", "星光"), ("antenna.radiowaves.left.and.right", "无线信号")
    ]
    static let imageExtensions = ["png", "jpg", "jpeg", "webp", "icns", "tiff", "gif", "heic"]

    static func defaultSymbol(for runtime: ToolRuntimeKind) -> String {
        switch runtime {
        case .webURL: return "globe"
        case .webBundle: return "folder"
        case .command: return "terminal"
        }
    }

    static func normalize(_ raw: String?) -> String? {
        guard let value = raw?.trimmingCharacters(in: .whitespacesAndNewlines), !value.isEmpty else { return nil }
        return value
    }

    static func displayPath(_ url: URL, homeDirectory: URL = FileManager.default.homeDirectoryForCurrentUser) -> String {
        let prefix = homeDirectory.path + "/"
        return url.path.hasPrefix(prefix) ? "~/" + url.path.dropFirst(prefix.count) : url.path
    }

    static func resolve(
        _ raw: String?, runtime: ToolRuntimeKind,
        homeDirectory: URL = FileManager.default.homeDirectoryForCurrentUser,
        fileExists: (String) -> Bool = { FileManager.default.fileExists(atPath: $0) },
        symbolExists: (String) -> Bool = { NSImage(systemSymbolName: $0, accessibilityDescription: nil) != nil }
    ) -> ResolvedToolIcon {
        guard let value = normalize(raw),
              let icon = try? parse(value, homeDirectory: homeDirectory, fileExists: fileExists, symbolExists: symbolExists)
        else { return .symbol(defaultSymbol(for: runtime)) }
        return icon
    }

    static func validate(
        _ raw: String?,
        homeDirectory: URL = FileManager.default.homeDirectoryForCurrentUser,
        fileExists: (String) -> Bool = { FileManager.default.fileExists(atPath: $0) },
        symbolExists: (String) -> Bool = { NSImage(systemSymbolName: $0, accessibilityDescription: nil) != nil }
    ) -> String? {
        guard let value = normalize(raw) else { return nil }
        do {
            let icon = try parse(value, homeDirectory: homeDirectory, fileExists: fileExists, symbolExists: symbolExists)
            switch icon {
            case .emoji where value.count > 2: return "Emoji 图标最多可输入 2 个字符。"
            case .imageFile(let url) where !imageExtensions.contains(url.pathExtension.lowercased()):
                return "仅支持常见图片格式（\(imageExtensions.joined(separator: "、"))）。"
            default: return nil
            }
        } catch { return error.localizedDescription }
    }

    private static func parse(
        _ value: String, homeDirectory: URL, fileExists: (String) -> Bool, symbolExists: (String) -> Bool
    ) throws -> ResolvedToolIcon {
        let isFileURL = value.lowercased().hasPrefix("file://")
        if isFileURL || value.hasPrefix("/") || value.hasPrefix("~/") ||
            imageExtensions.contains((value as NSString).pathExtension.lowercased()) {
            let url: URL
            if isFileURL {
                guard let file = URL(string: value), file.isFileURL,
                      ["", "localhost"].contains(file.host?.lowercased() ?? ""), file.path.hasPrefix("/") else {
                    throw ToolboxValidationError.invalid("请选择本机的图片文件。")
                }
                url = file
            } else if value.hasPrefix("~/") {
                url = homeDirectory.appendingPathComponent(String(value.dropFirst(2)), isDirectory: false)
            } else {
                guard !value.contains("://") else { throw ToolboxValidationError.invalid("请选择本机的图片文件。") }
                url = URL(fileURLWithPath: value, isDirectory: false)
            }
            let file = url.standardizedFileURL
            guard !file.path.contains("\0"), fileExists(file.path) else {
                throw ToolboxValidationError.invalid("图标图片文件不存在。")
            }
            return .imageFile(file)
        }
        if value.utf8.allSatisfy({ $0 < 128 }) {
            guard value.allSatisfy({ $0.isLetter || $0.isNumber || "._-".contains($0) }), symbolExists(value) else {
                throw ToolboxValidationError.invalid("未找到该 SF Symbol 图标，请检查名称或改用 Emoji / 本地图片。")
            }
            return .symbol(value)
        }
        return .emoji(String(value.prefix(1)))
    }
}

typealias WebToolItem = CustomToolItem

struct CustomToolItem: Identifiable, Codable, Equatable {
    var id = UUID()
    var name: String
    var runtime: ToolRuntimeKind = .webURL
    var urlString: String?
    var size: WebToolSize = .standard
    var allowInsecureHTTP = false
    var healthUrl: String?
    var startCmd: [String]?
    var autoStart = false
    var bundlePath: String?
    var entryFile: String?
    var cmd: [String]?
    var cwd: String?
    var timeoutSec: Double?
    var icon: String?

    enum CodingKeys: String, CodingKey {
        case id, name, runtime, size, urlString = "url", allowInsecureHTTP, healthUrl, startCmd, autoStart
        case bundlePath, entryFile, cmd, cwd, timeoutSec, icon
    }

    var url: URL? {
        switch runtime {
        case .command: return nil
        case .webURL: return urlString.flatMap { URL(string: $0) }
        case .webBundle:
            var components = URLComponents()
            components.scheme = "aihud-bundle"
            components.host = id.uuidString.lowercased()
            components.path = "/" + (bundleIsDirectory ? entryFile ?? "index.html" : "index.html")
            return components.url
        }
    }

    var bundleLocation: URL {
        URL(fileURLWithPath: ((bundlePath ?? "") as NSString).expandingTildeInPath)
    }

    var bundleIsDirectory: Bool {
        var directory: ObjCBool = false
        if FileManager.default.fileExists(atPath: bundleLocation.path, isDirectory: &directory) {
            return directory.boolValue
        }
        return !["html", "htm"].contains(bundleLocation.pathExtension.lowercased())
    }

    var displayEndpoint: String {
        if runtime == .command { return cmd?.first ?? "" }
        if runtime == .webBundle { return bundlePath ?? "" }
        guard let urlString, let components = URLComponents(string: urlString),
              let host = components.host else { return "" }
        var result = host.contains(":") ? "[\(host)]" : host
        if let port = components.port {
            result += ":\(port)"
        }
        let path = components.path
        if !path.isEmpty && path != "/" {
            result += path
        }
        if let query = components.query, !query.isEmpty {
            result += "?\(query)"
        }
        return result
    }
}

extension CustomToolItem {
    private enum LegacyKey: CodingKey { case urlString }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        let legacy = try decoder.container(keyedBy: LegacyKey.self)
        self.init(
            id: try c.decodeIfPresent(UUID.self, forKey: .id) ?? UUID(),
            name: try c.decode(String.self, forKey: .name),
            runtime: try c.decodeIfPresent(ToolRuntimeKind.self, forKey: .runtime) ?? .webURL,
            urlString: try c.decodeIfPresent(String.self, forKey: .urlString) ?? legacy.decodeIfPresent(String.self, forKey: .urlString),
            size: try c.decodeIfPresent(WebToolSize.self, forKey: .size) ?? .standard,
            allowInsecureHTTP: try c.decodeIfPresent(Bool.self, forKey: .allowInsecureHTTP) ?? false,
            healthUrl: try c.decodeIfPresent(String.self, forKey: .healthUrl),
            startCmd: try c.decodeIfPresent([String].self, forKey: .startCmd),
            autoStart: try c.decodeIfPresent(Bool.self, forKey: .autoStart) ?? false,
            bundlePath: try c.decodeIfPresent(String.self, forKey: .bundlePath),
            entryFile: try c.decodeIfPresent(String.self, forKey: .entryFile),
            cmd: try c.decodeIfPresent([String].self, forKey: .cmd),
            cwd: try c.decodeIfPresent(String.self, forKey: .cwd),
            timeoutSec: try c.decodeIfPresent(Double.self, forKey: .timeoutSec),
            icon: try c.decodeIfPresent(String.self, forKey: .icon)
        )
        self = try validated()
    }

    func validated() throws -> Self {
        var result = self
        result.name = try WebToolValidator.validateName(name)
        // An unavailable image or symbol should never prevent loading the other tools.
        result.icon = ToolIconResolver.normalize(icon)
        switch runtime {
        case .webURL:
            result.urlString = try WebToolValidator.validateURL(urlString ?? "", allowInsecureHTTP: allowInsecureHTTP)
            if let healthUrl {
                result.healthUrl = try WebToolValidator.validateURL(healthUrl, allowInsecureHTTP: allowInsecureHTTP)
            }
            if let startCmd { try ToolArguments.validate(startCmd) }
        case .webBundle:
            let entry = entryFile ?? "index.html"
            guard let bundlePath, !bundlePath.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty,
                  !bundlePath.contains("\0"), bundleIsDirectory || ["html", "htm"].contains(bundleLocation.pathExtension.lowercased()),
                  !entry.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty,
                  !entry.hasPrefix("/"), !entry.contains("\\"), !entry.contains("\0"),
                  !entry.split(separator: "/").contains("..") else {
                throw ToolboxValidationError.invalid("请选择本地 HTML 文件或目录，入口文件须为目录内的相对路径。")
            }
        case .command:
            try ToolArguments.validate(cmd ?? [])
            if let timeoutSec {
                guard timeoutSec.isFinite && timeoutSec > 0 else {
                    throw ToolboxValidationError.invalid("超时须为正数。")
                }
                result.timeoutSec = min(60, max(1, timeoutSec))
            }
            if cwd?.contains("\0") == true { throw ToolboxValidationError.invalid("工作目录无效。") }
        }
        return result
    }
}

enum ToolArguments {
    static func validate(_ argv: [String]) throws {
        guard let first = argv.first, !first.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty,
              !argv.contains(where: { $0.contains("\0") }) else {
            throw ToolboxValidationError.invalid("请填写有效的可执行程序和参数。")
        }
    }

    // Only quoting and escaping. No shell expansions, operators or substitutions.
    static func parse(_ input: String) throws -> [String] {
        var result: [String] = []
        var quote: Character?
        var escaped = false
        var word: String?
        for char in input {
            if escaped {
                escaped = false
            } else if char == "\\" && quote != "'" {
                escaped = true
                continue
            } else if let current = quote {
                if char == current { quote = nil; continue }
            } else if char == "'" || char == "\"" {
                quote = char
                if word == nil { word = "" }
                continue
            } else if char.isWhitespace {
                if let word { result.append(word) }
                word = nil
                continue
            }
            if word == nil { word = "" }
            word?.append(char)
        }
        guard quote == nil, !escaped else { throw ToolboxValidationError.invalid("请补全引号或转义字符。") }
        if let word { result.append(word) }
        try validate(result)
        return result
    }

    static func display(_ args: [String]?) -> String {
        (args ?? []).map { arg in
            if !arg.isEmpty && !arg.contains(where: { $0.isWhitespace || "'\"\\".contains($0) }) { return arg }
            return "\"" + arg.replacingOccurrences(of: "\\", with: "\\\\")
                .replacingOccurrences(of: "\"", with: "\\\"") + "\""
        }.joined(separator: " ")
    }
}

enum HostBridgePolicy {
    static func isTrustedOrigin(for item: CustomToolItem, loadedURL: URL?) -> Bool {
        guard let url = loadedURL else { return false }
        switch item.runtime {
        case .webBundle: return url.scheme == "aihud-bundle"
        case .webURL:
            return ["http", "https"].contains(url.scheme?.lowercased() ?? "") &&
                ["localhost", "127.0.0.1", "[::1]", "::1"].contains(url.host?.lowercased() ?? "")
        case .command: return false
        }
    }
}

// requestPath is percent-encoded. Decode once before checking path components.
func resolveBundleFile(root: URL, requestPath: String) -> URL? {
    guard root.isFileURL, let path = requestPath.removingPercentEncoding,
          !path.contains("\0"), !path.contains("\\"), !path.split(separator: "/").contains("..") else { return nil }
    let base = root.standardizedFileURL.resolvingSymlinksInPath()
    let target = base.appendingPathComponent(path).standardizedFileURL.resolvingSymlinksInPath()
    guard target.path.hasPrefix(base.path + "/") else { return nil }
    return target
}

enum ToolboxValidationError: LocalizedError, Equatable {
    case invalid(String)
    case emptyName
    case nameTooLong(maxLength: Int)
    case emptyURL
    case missingScheme
    case unsupportedScheme(String)
    case missingHost
    case insecureRemoteHTTP
    case malformedURL

    var errorDescription: String? {
        switch self {
        case .invalid(let reason): return reason
        case .emptyName:
            return "请输入工具名称。"
        case .nameTooLong(let maxLength):
            return "工具名称不能超过 \(maxLength) 个字符。"
        case .emptyURL:
            return "请输入工具链接。"
        case .missingScheme:
            return "链接须以 https:// 或 http:// 开头。"
        case .unsupportedScheme:
            return "仅支持 https:// 或 http:// 链接。"
        case .missingHost:
            return "链接缺少有效的主机地址。"
        case .insecureRemoteHTTP:
            return "请使用 HTTPS，或确认信任该地址后勾选允许明文 HTTP。"
        case .malformedURL:
            return "链接格式无效，请检查后重试。"
        }
    }
}

enum WebToolValidator {
    static let maxNameLength = 40

    static func validateName(_ raw: String) throws -> String {
        let trimmed = raw.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !trimmed.isEmpty else {
            throw ToolboxValidationError.emptyName
        }
        guard trimmed.count <= maxNameLength else {
            throw ToolboxValidationError.nameTooLong(maxLength: maxNameLength)
        }
        return trimmed
    }

    static func validateURL(_ raw: String, allowInsecureHTTP: Bool = false) throws -> String {
        let trimmed = raw.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !trimmed.isEmpty else {
            throw ToolboxValidationError.emptyURL
        }
        // Reject scheme-less strings early and detect dangerous schemes cleanly
        guard let colonIndex = trimmed.firstIndex(of: ":") else {
            throw ToolboxValidationError.missingScheme
        }
        let prefixBeforeColon = String(trimmed[..<colonIndex])
        if prefixBeforeColon.contains("/") || prefixBeforeColon.contains(".") {
            throw ToolboxValidationError.missingScheme
        }
        let rawScheme = prefixBeforeColon.lowercased()
        guard rawScheme == "https" || rawScheme == "http" else {
            throw ToolboxValidationError.unsupportedScheme(rawScheme)
        }
        guard trimmed.dropFirst(prefixBeforeColon.count).hasPrefix("://") else {
            throw ToolboxValidationError.malformedURL
        }
        guard !trimmed.contains("\\"), !trimmed.contains(where: \.isWhitespace),
              var components = URLComponents(string: trimmed), components.user == nil, components.password == nil,
              components.port.map({ (1...65535).contains($0) }) ?? true else {
            throw ToolboxValidationError.malformedURL
        }
        components.scheme = rawScheme
        guard let host = components.host?.trimmingCharacters(in: .whitespacesAndNewlines),
              !host.isEmpty else {
            throw ToolboxValidationError.missingHost
        }
        guard let asciiHost = components.url?.host, asciiHost.utf8.count <= 254 else {
            throw ToolboxValidationError.malformedURL
        }
        if host.hasPrefix("[") && host.hasSuffix("]") {
            var address = in6_addr()
            guard inet_pton(AF_INET6, String(host.dropFirst().dropLast()), &address) == 1 else {
                throw ToolboxValidationError.malformedURL
            }
        } else {
            let domain = asciiHost.hasSuffix(".") ? String(asciiHost.dropLast()) : asciiHost
            let labels = domain.split(separator: ".", omittingEmptySubsequences: false)
            let numeric = labels.allSatisfy { $0.allSatisfy(\.isNumber) }
            if numeric {
                var address = in_addr()
                guard inet_pton(AF_INET, domain, &address) == 1 else { throw ToolboxValidationError.malformedURL }
            }
            guard labels.allSatisfy({ label in
                (1...63).contains(label.count) && label.first != "-" && label.last != "-" &&
                    label.allSatisfy { $0.isASCII && ($0.isLetter || $0.isNumber || $0 == "-") }
            }) else {
                throw ToolboxValidationError.malformedURL
            }
        }
        if rawScheme == "http" && !allowInsecureHTTP && !isLocalOrLANHost(host) {
            throw ToolboxValidationError.insecureRemoteHTTP
        }
        guard let normalized = components.string, URL(string: normalized) != nil else {
            throw ToolboxValidationError.malformedURL
        }
        return normalized
    }

    static func validateItem(
        id: UUID = UUID(),
        name: String,
        urlString: String,
        size: WebToolSize = .standard
    ) throws -> WebToolItem {
        let validName = try validateName(name)
        let validURL = try validateURL(urlString)
        return WebToolItem(id: id, name: validName, urlString: validURL, size: size)
    }

    static func isLocalOrLANHost(_ rawHost: String) -> Bool {
        var host = rawHost.lowercased()
        if host.hasPrefix("[") && host.hasSuffix("]") && host.count >= 2 {
            host = String(host.dropFirst().dropLast())
        }
        if host.hasSuffix(".") && host.count > 1 {
            host = String(host.dropLast())
        }
        if host == "localhost" || host.hasSuffix(".localhost") {
            return true
        }
        if host == "::1" || host == "0:0:0:0:0:0:0:1" {
            return true
        }
        if host.hasSuffix(".local") && host.count > ".local".count {
            return true
        }
        let octets = host.split(separator: ".", omittingEmptySubsequences: false)
        if octets.count == 4 {
            let parsed = octets.compactMap { part -> UInt8? in
                guard !part.isEmpty, part.allSatisfy(\.isASCII), part.allSatisfy(\.isNumber) else {
                    return nil
                }
                return UInt8(part)
            }
            if parsed.count == 4 {
                let a = parsed[0]
                let b = parsed[1]
                if a == 127 { return true }                       // 127.0.0.0/8 loopback
                if a == 10 { return true }                        // 10.0.0.0/8 private
                if a == 172 && (16...31).contains(b) { return true } // 172.16.0.0/12 private
                if a == 192 && b == 168 { return true }           // RFC 1918 private
            }
        }
        return false
    }
}

enum ToolboxStoreError: LocalizedError {
    case corruptConfig(path: String)
    case itemNotFound

    var errorDescription: String? {
        switch self {
        case .corruptConfig(let path):
            return "工具箱配置格式损坏，已保留原文件（\(path)），请修复后重试。"
        case .itemNotFound:
            return "未找到要修改的工具条目。"
        }
    }
}

private struct ToolboxDocument: Codable {
    var version: Int = 1
    var tools: [WebToolItem]
}

final class ToolboxStore {
    static var defaultURL: URL {
        FileManager.default.homeDirectoryForCurrentUser
            .appendingPathComponent(".config/ai-quota-hud/toolbox.json")
    }

    let fileURL: URL

    init(fileURL: URL = ToolboxStore.defaultURL) {
        self.fileURL = fileURL
    }

    func load() throws -> [WebToolItem] {
        guard FileManager.default.fileExists(atPath: fileURL.path) else {
            return []
        }
        let data = try Data(contentsOf: fileURL)
        guard !data.isEmpty else {
            throw ToolboxStoreError.corruptConfig(path: fileURL.path)
        }
        let decoder = JSONDecoder()
        if let doc = try? decoder.decode(ToolboxDocument.self, from: data) {
            return doc.tools
        }
        if let list = try? decoder.decode([WebToolItem].self, from: data) {
            return list
        }
        throw ToolboxStoreError.corruptConfig(path: fileURL.path)
    }

    func save(_ items: [WebToolItem]) throws {
        let directory = fileURL.deletingLastPathComponent()
        try FileManager.default.createDirectory(
            at: directory,
            withIntermediateDirectories: true,
            attributes: [.posixPermissions: 0o700]
        )

        let encoder = JSONEncoder()
        encoder.outputFormatting = [.prettyPrinted, .sortedKeys]
        let payload = ToolboxDocument(version: 1, tools: try items.map { try $0.validated() })
        let data = try encoder.encode(payload)

        var template = directory.appendingPathComponent(".toolbox.XXXXXX").path.utf8CString
        let fd = template.withUnsafeMutableBufferPointer { mkstemp($0.baseAddress!) }
        guard fd >= 0 else { throw posixError() }
        let tempPath = template.withUnsafeBufferPointer { String(cString: $0.baseAddress!) }
        let file = FileHandle(fileDescriptor: fd, closeOnDealloc: true)
        defer { _ = unlink(tempPath) }
        guard fchmod(fd, 0o600) == 0 else { throw posixError() }
        try file.write(contentsOf: data)
        try file.synchronize()
        try file.close()
        guard rename(tempPath, fileURL.path) == 0 else { throw posixError() }
    }

    @discardableResult
    func add(_ item: WebToolItem) throws -> [WebToolItem] {
        let validated = try item.validated()
        var items = try load()
        items.append(validated)
        try save(items)
        return items
    }

    @discardableResult
    func update(_ item: WebToolItem) throws -> [WebToolItem] {
        let validated = try item.validated()
        var items = try load()
        guard let idx = items.firstIndex(where: { $0.id == validated.id }) else {
            throw ToolboxStoreError.itemNotFound
        }
        items[idx] = validated
        try save(items)
        return items
    }

    @discardableResult
    func delete(id: UUID) throws -> [WebToolItem] {
        var items = try load()
        items.removeAll { $0.id == id }
        try save(items)
        return items
    }

    @discardableResult
    func move(id: UUID, by offset: Int) throws -> [WebToolItem] {
        var items = try load()
        guard let fromIndex = items.firstIndex(where: { $0.id == id }) else {
            throw ToolboxStoreError.itemNotFound
        }
        let targetIndex = max(0, min(items.count - 1, fromIndex + offset))
        if targetIndex != fromIndex {
            let item = items.remove(at: fromIndex)
            items.insert(item, at: targetIndex)
            try save(items)
        }
        return items
    }

    @discardableResult
    func reorder(ids: [UUID]) throws -> [WebToolItem] {
        let items = try load()
        let byID = Dictionary(uniqueKeysWithValues: items.map { ($0.id, $0) })
        var ordered: [WebToolItem] = []
        var seen = Set<UUID>()
        for id in ids {
            if let item = byID[id], seen.insert(id).inserted {
                ordered.append(item)
            }
        }
        for item in items where !seen.contains(item.id) {
            ordered.append(item)
        }
        try save(ordered)
        return ordered
    }

    private func posixError() -> POSIXError {
        POSIXError(POSIXErrorCode(rawValue: errno) ?? .EIO)
    }
}

enum HUDWindowLayout {
    static let standardWidth: CGFloat = 356
    static let collapsedSize = CGSize(width: 240, height: 34)

    static func clampedWebToolSize(
        _ targetSize: CGSize,
        visibleFrame: CGRect?,
        edgeMargin: CGFloat = 8,
        bottomMargin: CGFloat = 4
    ) -> CGSize {
        guard let vf = visibleFrame else { return targetSize }
        let maxW = max(120, vf.width - edgeMargin * 2)
        let maxH = max(120, vf.height - bottomMargin * 2)
        return CGSize(
            width: round(min(targetSize.width, maxW)),
            height: round(min(targetSize.height, maxH))
        )
    }

    /// Top-anchored window resizing that keeps the window completely inside `visibleFrame`.
    static func resizedFrame(
        currentFrame: CGRect,
        targetSize: CGSize,
        visibleFrame: CGRect,
        edgeMargin: CGFloat = 8,
        bottomMargin: CGFloat = 4
    ) -> CGRect {
        let size = clampedWebToolSize(
            targetSize,
            visibleFrame: visibleFrame,
            edgeMargin: edgeMargin,
            bottomMargin: bottomMargin
        )
        let rawY = currentFrame.maxY - size.height
        let minY = visibleFrame.minY + bottomMargin
        let maxY = max(minY, visibleFrame.maxY - size.height - bottomMargin)
        let y = round(min(max(rawY, minY), maxY))

        let minX = visibleFrame.minX + edgeMargin
        let maxX = max(minX, visibleFrame.maxX - size.width - edgeMargin)
        let x = round(min(max(currentFrame.origin.x, minX), maxX))

        return CGRect(x: x, y: y, width: size.width, height: size.height)
    }
}
