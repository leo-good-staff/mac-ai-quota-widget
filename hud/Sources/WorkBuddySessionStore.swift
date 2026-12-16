import Foundation
import Darwin

struct WorkBuddySessionStore {
    var url = FileManager.default.homeDirectoryForCurrentUser
        .appendingPathComponent(".config/ai-quota-hud/workbuddy-session.json")

    static func header(_ cookies: [HTTPCookie], now: Date = Date()) -> String {
        let billingPath = "/billing/meter/get-user-resource-summary"
        return cookies.filter { cookie in
            let domain = cookie.domain.lowercased()
            let path = cookie.path
            return ["workbuddy.cn", ".workbuddy.cn", "www.workbuddy.cn", ".www.workbuddy.cn"].contains(domain)
                && (cookie.expiresDate ?? .distantFuture) > now
                && (path == billingPath || billingPath.hasPrefix(path.hasSuffix("/") ? path : path + "/"))
                && !cookie.name.contains(";") && !cookie.value.contains(";")
                && (cookie.name + cookie.value).rangeOfCharacter(from: .controlCharacters) == nil
        }.sorted { $0.path.count > $1.path.count }
            .map { "\($0.name)=\($0.value)" }.joined(separator: "; ")
    }

    func read() throws -> [String: String] {
        try JSONDecoder().decode([String: String].self, from: Data(contentsOf: url))
    }

    func save(cookie: String, userAgent: String) throws {
        guard !cookie.isEmpty, !userAgent.isEmpty,
              (cookie + userAgent).rangeOfCharacter(from: .controlCharacters) == nil else {
            throw CocoaError(.fileWriteInvalidFileName)
        }
        let data = try JSONEncoder().encode(["cookie": cookie, "user_agent": userAgent])
        let directory = url.deletingLastPathComponent()
        try FileManager.default.createDirectory(at: directory, withIntermediateDirectories: true,
                                                attributes: [.posixPermissions: 0o700])
        var template = directory.appendingPathComponent(".workbuddy.XXXXXX").path.utf8CString
        let fd = template.withUnsafeMutableBufferPointer { mkstemp($0.baseAddress!) }
        guard fd >= 0 else { throw CocoaError(.fileWriteUnknown) }
        let temp = template.withUnsafeBufferPointer { String(cString: $0.baseAddress!) }
        defer { _ = unlink(temp) }
        let handle = FileHandle(fileDescriptor: fd, closeOnDealloc: true)
        guard fchmod(fd, 0o600) == 0 else { throw CocoaError(.fileWriteNoPermission) }
        try handle.write(contentsOf: data)
        try handle.synchronize()
        try handle.close()
        guard rename(temp, url.path) == 0 else { throw CocoaError(.fileWriteUnknown) }
    }
}
