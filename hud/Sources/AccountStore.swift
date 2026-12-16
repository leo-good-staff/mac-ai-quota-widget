import Foundation
import Security

public struct SavedTOTPAccount: Identifiable, Equatable, Sendable {
    public let id: UUID
    public let label: String
    public let secret: Data
    public let configuration: TOTPConfiguration

    public init(
        id: UUID = UUID(),
        label: String,
        secret: Data,
        configuration: TOTPConfiguration
    ) throws {
        let normalizedLabel = label.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !normalizedLabel.isEmpty else {
            throw AccountStoreError.invalidLabel
        }
        guard !secret.isEmpty else {
            throw AccountStoreError.invalidSecret
        }
        guard
            configuration.digits == 6 || configuration.digits == 8,
            configuration.period > 0
        else {
            throw AccountStoreError.invalidConfiguration
        }

        self.id = id
        self.label = normalizedLabel
        self.secret = secret
        self.configuration = configuration
    }

    public func code(at date: Date) -> String? {
        try? TOTP.generate(secret: secret, configuration: configuration, at: date)
    }

    public func secondsRemaining(at date: Date) -> Int {
        let period = Double(configuration.period)
        let secondsElapsed = floor(date.timeIntervalSince1970)
            .truncatingRemainder(dividingBy: period)
        return configuration.period - max(0, Int(secondsElapsed))
    }
}

public struct SavedTOTPAccountSummary: Identifiable, Equatable, Sendable {
    public let id: UUID
    public let label: String

    public init(id: UUID, label: String) {
        self.id = id
        self.label = label
    }
}

public enum AccountStoreError: Error, Equatable, LocalizedError, Sendable {
    case invalidLabel
    case invalidSecret
    case invalidConfiguration
    case corruptItem(account: String)
    case keychain(operation: String, status: OSStatus)

    public var errorDescription: String? {
        switch self {
        case .invalidLabel:
            return "账户名称不能为空。"
        case .invalidSecret:
            return "账户密钥不能为空。"
        case .invalidConfiguration:
            return "账户的 TOTP 参数无效。"
        case .corruptItem(let account):
            return "账户 \(account) 的钥匙串数据无法读取。"
        case .keychain(_, errSecAuthFailed), .keychain(_, errSecUserCanceled), .keychain(_, errSecInteractionNotAllowed):
            return "钥匙串未授权或已取消。请解锁钥匙串并允许 AIQuotaHUD 访问。"
        case .keychain(let operation, let status):
            return "\(operation)失败，钥匙串返回错误 \(status)。"
        }
    }
}

protocol TOTPAccountStoring: Sendable {
    func list() async throws -> [SavedTOTPAccountSummary]
    func load(id: UUID) async throws -> SavedTOTPAccount?
    func save(_ account: SavedTOTPAccount) async throws
    func delete(id: UUID) async throws
    func clearCache() async
}

extension TOTPAccountStoring {
    func clearCache() async {}
}

/// Process-lifetime in-memory cache around `TOTPAccountStoring`.
/// Secrets stay strictly in RAM and are released when the process exits.
actor CachingTOTPAccountStore: TOTPAccountStoring {
    private let base: any TOTPAccountStoring
    private var cache: [UUID: SavedTOTPAccount] = [:]

    init(wrapping base: any TOTPAccountStoring) {
        self.base = base
    }

    func list() async throws -> [SavedTOTPAccountSummary] {
        let summaries = try await base.list()
        let validByID = Dictionary(
            summaries.map { ($0.id, $0.label) },
            uniquingKeysWith: { _, latest in latest }
        )
        cache = cache.filter { id, account in
            guard let currentLabel = validByID[id] else { return false }
            return account.label == currentLabel
        }
        return summaries
    }

    func load(id: UUID) async throws -> SavedTOTPAccount? {
        if let cached = cache[id] {
            return cached
        }
        guard let account = try await base.load(id: id) else {
            cache.removeValue(forKey: id)
            return nil
        }
        cache[id] = account
        return account
    }

    func save(_ account: SavedTOTPAccount) async throws {
        try await base.save(account)
        cache[account.id] = account
    }

    func delete(id: UUID) async throws {
        try await base.delete(id: id)
        cache.removeValue(forKey: id)
    }

    func clearCache() async {
        cache.removeAll()
    }
}

// Serialize Security calls off the main actor, including waits for user authorization.
public actor AccountStore: TOTPAccountStoring {
    public static let productionService = "tech.luban.local-totp.saved-accounts"

    public func list() throws -> [SavedTOTPAccountSummary] {
        var query = serviceQuery
        query[kSecMatchLimit as String] = kSecMatchLimitAll
        query[kSecReturnAttributes as String] = true

        var result: CFTypeRef?
        let status = SecItemCopyMatching(query as CFDictionary, &result)
        if status == errSecItemNotFound {
            return []
        }
        guard status == errSecSuccess else {
            throw AccountStoreError.keychain(operation: "读取账户", status: status)
        }
        guard let rawItems = result as? [Any] else {
            throw AccountStoreError.corruptItem(account: "未知")
        }

        let summaries = try rawItems.map(decodeSummary)
        return summaries.sorted {
            let comparison = $0.label.localizedStandardCompare($1.label)
            if comparison == .orderedSame {
                return $0.id.uuidString < $1.id.uuidString
            }
            return comparison == .orderedAscending
        }
    }

    public func load(id: UUID) throws -> SavedTOTPAccount? {
        var query = serviceQuery
        query[kSecAttrAccount as String] = accountKey(for: id)
        query[kSecReturnAttributes as String] = true
        query[kSecReturnData as String] = true

        var result: CFTypeRef?
        let status = SecItemCopyMatching(query as CFDictionary, &result)
        if status == errSecItemNotFound {
            return nil
        }
        guard status == errSecSuccess else {
            throw AccountStoreError.keychain(operation: "读取账户", status: status)
        }
        guard let item = result as? [String: Any] else {
            throw AccountStoreError.corruptItem(account: accountKey(for: id))
        }
        return try Self.decodeAccount(item, expectedID: id)
    }

    public func save(_ account: SavedTOTPAccount) throws {
        let payload = StoredPayload(account: account)
        let data: Data
        do {
            data = try JSONEncoder().encode(payload)
        } catch {
            throw AccountStoreError.corruptItem(account: account.id.uuidString)
        }

        let attributes: [String: Any] = [
            kSecClass as String: kSecClassGenericPassword,
            kSecAttrService as String: Self.productionService,
            kSecAttrAccount as String: accountKey(for: account.id),
            kSecAttrLabel as String: account.label,
            kSecValueData as String: data,
        ]
        // No explicit kSecAttrAccess: write to the current system default
        // keychain, use the standard search list, and retain default access control.

        let status = SecItemAdd(attributes as CFDictionary, nil)
        guard status == errSecSuccess else {
            throw AccountStoreError.keychain(operation: "保存账户", status: status)
        }
    }

    public func delete(id: UUID) throws {
        var query = serviceQuery
        query[kSecAttrAccount as String] = accountKey(for: id)
        let status = SecItemDelete(query as CFDictionary)
        guard status == errSecSuccess else {
            throw AccountStoreError.keychain(operation: "删除账户", status: status)
        }
    }

    private var serviceQuery: [String: Any] {
        [
            kSecClass as String: kSecClassGenericPassword,
            kSecAttrService as String: Self.productionService,
        ]
    }

    private func accountKey(for id: UUID) -> String {
        id.uuidString.lowercased()
    }

    private func decodeSummary(_ rawItem: Any) throws -> SavedTOTPAccountSummary {
        guard
            let item = rawItem as? [String: Any],
            let accountKey = item[kSecAttrAccount as String] as? String,
            let id = UUID(uuidString: accountKey)
        else {
            throw AccountStoreError.corruptItem(account: "未知")
        }
        guard
            let label = item[kSecAttrLabel as String] as? String,
            !label.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty
        else {
            throw AccountStoreError.corruptItem(account: accountKey)
        }
        if item[kSecValueData as String] != nil {
            throw AccountStoreError.corruptItem(account: accountKey)
        }
        return SavedTOTPAccountSummary(id: id, label: label)
    }

    static func decodeAccount(
        _ item: [String: Any],
        expectedID: UUID
    ) throws -> SavedTOTPAccount {
        guard
            let accountKey = item[kSecAttrAccount as String] as? String,
            UUID(uuidString: accountKey) == expectedID
        else {
            throw AccountStoreError.corruptItem(account: expectedID.uuidString)
        }
        guard let data = item[kSecValueData as String] as? Data else {
            throw AccountStoreError.corruptItem(account: accountKey)
        }

        let payload: StoredPayload
        do {
            payload = try JSONDecoder().decode(StoredPayload.self, from: data)
        } catch {
            throw AccountStoreError.corruptItem(account: accountKey)
        }

        guard
            payload.version == StoredPayload.currentVersion,
            let algorithm = TOTPAlgorithm(rawValue: payload.algorithm)
        else {
            throw AccountStoreError.corruptItem(account: accountKey)
        }

        do {
            return try SavedTOTPAccount(
                id: expectedID,
                label: payload.label,
                secret: payload.secret,
                configuration: TOTPConfiguration(
                    algorithm: algorithm,
                    digits: payload.digits,
                    period: payload.period
                )
            )
        } catch {
            throw AccountStoreError.corruptItem(account: accountKey)
        }
    }
}

struct StoredPayload: Codable {
    static let currentVersion = 1

    let version: Int
    let label: String
    let secret: Data
    let algorithm: String
    let digits: Int
    let period: Int

    init(account: SavedTOTPAccount) {
        version = Self.currentVersion
        label = account.label
        secret = account.secret
        algorithm = account.configuration.algorithm.rawValue
        digits = account.configuration.digits
        period = account.configuration.period
    }
}
