import Foundation
import Darwin

/// Shared with the terminal client. A missing file follows the snapshot default.
struct AccountViewStore {
    static var snapshotURL: URL {
        let override = ProcessInfo.processInfo.environment["AI_QUOTA_HOME"]?.trimmingCharacters(in: .whitespacesAndNewlines)
        guard let override, !override.isEmpty else { return DaemonConfigStore.defaultSnapshotURL }
        return URL(fileURLWithPath: (override as NSString).expandingTildeInPath)
            .appendingPathComponent(DaemonConfigStore.snapshotFileName)
    }

    private let directory: URL
    init(root: URL) { directory = root.appendingPathComponent("view-selection/local") }

    private struct Choice: Codable {
        let version: Int
        let account_key: String
        let updated_at: String
    }

    func select(_ key: String, channel: String) throws {
        guard DaemonProviderMeta.key(channel) != nil, AccountText.key(key) != nil else { throw POSIXError(.EINVAL) }
        let choice = Choice(version: 1, account_key: key, updated_at: ISO8601DateFormatter().string(from: Date()))
        let data = try JSONEncoder().encode(choice)
        try FileManager.default.createDirectory(at: directory, withIntermediateDirectories: true,
                                                attributes: [.posixPermissions: 0o700])
        try FileManager.default.setAttributes([.posixPermissions: 0o700], ofItemAtPath: directory.path)
        let lock = open(directory.appendingPathComponent(channel + ".lock").path, O_RDWR | O_CREAT, 0o600)
        guard lock >= 0 else { throw POSIXError(.EIO) }
        defer { close(lock) }
        guard flock(lock, LOCK_EX | LOCK_NB) == 0 else { throw POSIXError(.EIO) }
        let temp = directory.appendingPathComponent(UUID().uuidString)
        let fd = open(temp.path, O_WRONLY | O_CREAT | O_EXCL, 0o600)
        guard fd >= 0 else { throw POSIXError(.EIO) }
        defer { unlink(temp.path) }
        let file = FileHandle(fileDescriptor: fd, closeOnDealloc: true)
        try file.write(contentsOf: data)
        try file.close()
        guard rename(temp.path, directory.appendingPathComponent(channel + ".json").path) == 0 else {
            throw POSIXError(.EIO)
        }
    }

    func project(_ snapshot: WidgetSnapshot) -> WidgetSnapshot {
        WidgetSnapshot(generatedAt: snapshot.generatedAt, channels: snapshot.channels.map(project),
                       autoRefreshEnabled: snapshot.autoRefreshEnabled, providerRegistry: snapshot.providerRegistry)
    }

    private func project(_ card: ChannelQuota) -> ChannelQuota {
        guard DaemonProviderMeta.key(card.id) != nil else { return card }
        // An anonymous reading never consults either generation of preferences.
        if card.accounts.isEmpty && card.accountIssue == nil && card.selectedKey == nil { return card }
        let url = directory.appendingPathComponent(card.id + ".json")
        var selected = card.selectedKey
        var issue = card.accountIssue
        do {
            let choice = try JSONDecoder().decode(Choice.self, from: Data(contentsOf: url))
            guard choice.version == 1, ParserUtil.parseISO(choice.updated_at) != nil,
                  let key = AccountText.key(choice.account_key) else { throw POSIXError(.EINVAL) }
            selected = key
        } catch let e as CocoaError where e.code == .fileReadNoSuchFile || e.code == .fileNoSuchFile {
            // No preference: use only the declared default or the sole surviving member.
        } catch {
            selected = nil
            issue = "账号选择已损坏"
        }
        let visible = card.accounts.filter { !$0.removed }
        var target = visible.first { $0.id == selected }
        if target == nil && issue == nil {
            if visible.count == 1 { target = visible.first }
            else { issue = "所选账号已移除" }
        }
        var result = target?.reading ?? ChannelQuota(id: card.id, name: card.name, gauges: [],
                                                     subText: nil, detailTooltip: nil, isStale: false)
        result.defaultIcon = card.defaultIcon
        result.accounts = visible
        result.selectedKey = target?.id
        result.accountIssue = issue
        if let issue, target == nil {
            result.alert = ChannelAlert(badge: "请重选", detail: issue, isError: true)
        }
        return result
    }
}

enum AccountDirectoryRefresh {
    /// Write responses drop identity fields by contract, so a fresh read-only listing wins.
    static func merged(_ providers: [AccountDirectory], fresh: AccountDirectory?,
                       providerID: String) -> [AccountDirectory] {
        guard let fresh, let index = providers.firstIndex(where: { $0.providerID == providerID }) else {
            return providers
        }
        var updated = providers
        updated[index] = fresh
        return updated
    }
}

struct AccountDirectory: Decodable, Equatable {
    struct Member: Decodable, Identifiable, Equatable {
        let account_key: String
        let alias: String?
        let source_kind: String?
        let claim_digest: String?
        let org_name: String?
        let is_default: Bool?
        let state: String?
        let email: String?
        let plan: String?
        let sourceLabel: String?
        let readonly: Bool
        var removed: Bool { state == "account_missing" }
        var id: String { account_key }
        var name: AccountName { AccountName(id, alias: alias, organization: org_name) }
        /// Read-only rows are the machine's own default account and must never reach a write action.
        var showsWriteActions: Bool { !readonly }
        /// Every visible field, so a silent poll notices identity and source changes too.
        var signature: String {
            [id, alias ?? "", String(is_default ?? false), state ?? "", email ?? "", plan ?? "",
             org_name ?? "", sourceLabel ?? "", String(readonly)].joined(separator: "\u{1}")
        }

        enum CodingKeys: String, CodingKey {
            case account_key, alias, source_kind, claim_digest, org_name, is_default, state
            case email, plan, source_label, readonly
        }

        init(from decoder: Decoder) throws {
            let values = try decoder.container(keyedBy: CodingKeys.self)
            account_key = try values.decode(String.self, forKey: .account_key)
            alias = try values.decodeIfPresent(String.self, forKey: .alias)
            source_kind = try values.decodeIfPresent(String.self, forKey: .source_kind)
            claim_digest = try values.decodeIfPresent(String.self, forKey: .claim_digest)
            org_name = try values.decodeIfPresent(String.self, forKey: .org_name)
            is_default = try values.decodeIfPresent(Bool.self, forKey: .is_default)
            state = try values.decodeIfPresent(String.self, forKey: .state)
            email = AccountText.email(try values.decodeIfPresent(String.self, forKey: .email))
            plan = AccountText.safe(try values.decodeIfPresent(String.self, forKey: .plan))
            sourceLabel = AccountText.source(try values.decodeIfPresent(String.self, forKey: .source_label))
            readonly = try values.decodeIfPresent(Bool.self, forKey: .readonly) ?? false
        }
    }

    let providerID: String
    let members: [Member]
    let capability: ExecutionCapability
    let quota: QuotaCapability
    let error: String?
    var standalone: Bool {
        if error == nil { return quota.quota_scope == "single_only" }
        return error == "unsupported" || (error == "source_missing" && quota.manage_mode != "ao_desktop_managed" && members.isEmpty)
    }
    var failed: Bool { error != nil && !standalone }

    enum CodingKeys: String, CodingKey { case provider_id, accounts, accounts_error }

    /// A snapshot can describe the current quota without identifying any member.
    init(placeholderFor provider: DaemonProviderMeta) {
        providerID = provider.id
        members = []
        capability = ExecutionCapability(exec_scope: nil, runtime_lock_basis: nil,
                                         runtime_lock_verified: nil, exec_verified: nil)
        quota = provider.quota
        error = nil
    }

    init(from decoder: Decoder) throws {
        let values = try decoder.container(keyedBy: CodingKeys.self)
        providerID = try values.decode(String.self, forKey: .provider_id)
        members = try values.decode([Member].self, forKey: .accounts)
        guard members.allSatisfy({ AccountText.key($0.id) != nil }), Set(members.map(\.id)).count == members.count
        else { throw CocoaError(.fileReadCorruptFile) }
        capability = try ExecutionCapability(from: decoder)
        quota = try QuotaCapability(from: decoder)
        error = try values.decodeIfPresent(String.self, forKey: .accounts_error)
    }
}
