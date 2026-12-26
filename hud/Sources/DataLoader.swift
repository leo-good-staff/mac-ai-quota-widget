import Foundation

enum AccountOperationError: LocalizedError, Equatable {
    case message(code: String?, text: String)

    var errorDescription: String? {
        if case let .message(_, text) = self { return text }
        return nil
    }

    static func from(code: String?, isAdd: Bool) -> Self {
        let text: String
        switch code {
        case "locked":
            text = "正在刷新配额，请稍后再试"
        case "login_cancelled":
            text = "已取消登录"
        case "login_failed":
            text = "登录未完成或已退出，请重试"
        case "launch_failed":
            text = "无法打开终端窗口，请重试"
        case "auth_required", "auth_blocked":
            text = "该目录未登录或登录态已失效，请先完成登录"
        case "duplicate_account", "conflict", "identity_conflict":
            text = "该账号或目录已登记，无需重复添加"
        case "isolation_unverified":
            text = "账号隔离核验未通过，暂不能添加"
        case "identity_unknown":
            text = "无法确认该目录的账号身份，请检查登录态"
        case "timeout":
            text = "登录或校验超时，请稍后重试"
        case "invalid_path", "invalid_codex_home", "invalid_gemini_dir":
            text = "目录路径无效，请选择有效的账号目录"
        case "forbidden_path":
            text = "禁止使用 ~/.ao/ 下的目录作为账号目录"
        case "invalid_alias":
            text = "别名格式无效，请调整后重试"
        case "invalid_request":
            text = "请求参数无效，请检查后重试"
        case "source_missing":
            text = "目录不存在或未找到对应 CLI 工具"
        case "source_unavailable":
            text = "对应 CLI 暂不可用，请稍后重试"
        case "account_missing":
            text = "未找到该账号，可能已被移除"
        case "unsupported":
            text = isAdd ? "当前来源暂不支持添加账号" : "当前来源暂不支持移除账号"
        case "registry_invalid":
            text = "本地账号登记异常，请检查后重试"
        case "network":
            text = "网络异常，请稍后重试"
        case "parse":
            text = "读取账号信息失败，请稍后重试"
        case "revocation_snapshot_failed", "revocation_failed", "revocation_registry_failed":
            text = "移除状态更新失败，请刷新列表后重试"
        default:
            text = isAdd ? "添加账号失败，请重试" : "移除账号失败，请重试"
        }
        return .message(code: code, text: text)
    }
}

/// Prefer the standalone snapshot. The bridge is optional and only owns routing in v2.
final class DataLoader: ObservableObject {
    // Clearing a revoked snapshot must not re-enable legacy fallback on the next poll.
    private var lastSnapshotHadAccounts = false
    @Published private(set) var widget: WidgetSnapshot? {
        didSet {
            if let widget {
                lastSnapshotHadAccounts = widget.channels.contains {
                    !$0.accounts.isEmpty || $0.accountIssue != nil || $0.selectedKey != nil
                }
                if needsDirectoryRefresh(widget, previous: oldValue) {
                    Task(priority: .utility) { @MainActor in
                        _ = await self.accountDirectories(for: self.activeAccountProviders)
                    }
                }
            } else {
                pendingAccountReads.values.forEach { $0.cancel() }
                pendingAccountReads.removeAll()
                cachedAccountDirectories.removeAll()
            }
        }
    }
    @Published private(set) var ao: AOSnapshot?
    @Published private(set) var aoAvailable = false
    @Published private(set) var aoOnline = AOBridgeHealthTracker().isOnline
    @Published private(set) var lastUpdated: Date?
    @Published private(set) var autoRefreshEnabled: Bool = true
    @Published private(set) var togglingAutoRefresh: Bool = false
    @Published private(set) var manualRefreshing: Bool = false
    @Published private(set) var refreshDone: Int = 0
    @Published private(set) var refreshTotal: Int = 0
    @Published private(set) var pendingChannels: Set<String> = []
    @Published private(set) var pacingSettings = AOPacingSettings(enabled: true, surplusBoostEnabled: true)
    @Published private(set) var pacingConfigError: String?

    @Published private(set) var pools: AOPoolsPayload?
    private let poolSession: URLSession
    private var poolGeneration = 0

    let pacingConfigURL: URL
    static let daemonPath = NSHomeDirectory() + "/.local/bin/ai-quota-daemon"
    static let bridgePath = NSHomeDirectory() + "/.local/bin/ao-quota-bridge"
    private let snapshotQueue = DispatchQueue(label: "quota.snapshot", qos: .userInitiated)
    @Published private(set) var updatingAccount: String?
    @Published private(set) var cachedAccountDirectories: [String: AccountDirectory] = [:]
    private var pendingAccountReads: [String: Task<AccountDirectory, Error>] = [:]
    @Published private var accountErrors: [String: [String: String]] = [:]
    func accountError(channel: String, key: String) -> String? {
        accountErrors[channel]?[key]
    }
    private let accountTool: String
    private let activeLoginLock = NSLock()
    private var activeLoginHandle: ActiveLoginProcess?
    private let accountViews: AccountViewStore
    private let quotaURL: URL
    private let snapshotURL: URL?
    private let manualSnapshotURL: URL?
    private let aoURL: URL
    private let session: URLSession
    private var timer: Timer?
    private var fileSource: DispatchSourceFileSystemObject?
    private var manualFileSource: DispatchSourceFileSystemObject?
    private var refreshing = false
    private var aoHealth = AOBridgeHealthTracker()
    private var loadingAOSnapshot = false
    private var needsAOSnapshotReload = false
    private var needsPacingRefresh = false

    init(
        quotaURL: URL = AccountViewStore.snapshotURL,
        snapshotURL: URL? = nil,
        manualSnapshotURL: URL? = nil,
        aoURL: URL = URL(string: "http://127.0.0.1:17786/v1/snapshot")!,
        pacingConfigURL: URL = PacingConfigStore.defaultURL,
        injectedSession: URLSession? = nil,
        accountTool: String = DataLoader.daemonPath
    ) {
        self.quotaURL = quotaURL
        self.accountTool = accountTool
        accountViews = AccountViewStore(root: quotaURL.deletingLastPathComponent())
        self.snapshotURL = snapshotURL
        let legacyBridge = !FileManager.default.isExecutableFile(atPath: Self.daemonPath) &&
            FileManager.default.isExecutableFile(atPath: Self.bridgePath)
        self.manualSnapshotURL = manualSnapshotURL ?? (legacyBridge
            ? FileManager.default.homeDirectoryForCurrentUser.appendingPathComponent(".ao/state/quota-bridge/manual-widget-snapshot.json")
            : nil)
        self.aoURL = aoURL
        self.pacingConfigURL = pacingConfigURL
        let config = URLSessionConfiguration.ephemeral
        config.connectionProxyDictionary = [:] // never go through a system proxy
        config.timeoutIntervalForRequest = 4
        config.timeoutIntervalForResource = 6
        config.requestCachePolicy = .reloadIgnoringLocalCacheData
        self.session = injectedSession ?? URLSession(configuration: config)
        config.timeoutIntervalForRequest = 10
        config.timeoutIntervalForResource = 25
        self.poolSession = injectedSession ?? URLSession(configuration: config)
    }

    func start() {
        startPollingTimer() // Local reads and health probes continue while collection is paused.
        startFileWatch()
        refresh()
    }

    func stop() {
        stopPollingTimer()
        fileSource?.cancel()
        fileSource = nil
        manualFileSource?.cancel()
        manualFileSource = nil
    }

    private func startPollingTimer() {
        guard timer == nil else { return }
        timer = Timer.scheduledTimer(withTimeInterval: 10, repeats: true) { [weak self] _ in
            self?.refresh()
        }
    }

    private func stopPollingTimer() {
        timer?.invalidate()
        timer = nil
    }

    func refresh() {
        guard !refreshing else { return }
        refreshing = true
        loadWidgetSnapshot()
        loadAOSnapshot()
        refreshing = false
    }

    func setPacingEnabled(_ enabled: Bool) {
        updatePacingConfig { try PacingConfigStore.updateToggle(at: $0, enabled: enabled, surplusBoostEnabled: nil) }
    }

    func setSurplusBoostEnabled(_ enabled: Bool) {
        updatePacingConfig { try PacingConfigStore.updateToggle(at: $0, enabled: nil, surplusBoostEnabled: enabled) }
    }

    func setProviderDeficitGuard(provider: String, enabled: Bool) {
        updatePacingConfig { try PacingConfigStore.setProviderDeficitGuard(at: $0, provider: provider, enabled: enabled) }
    }

    private func updatePacingConfig(_ save: (URL) throws -> Void) {
        do {
            try save(pacingConfigURL)
            pacingConfigError = nil
            needsPacingRefresh = true
            loadAOSnapshot()
        } catch {
            pacingConfigError = "配置保存失败，请检查文件或稍后重试"
        }
    }

    private func refreshBridgeSnapshot() async {
        var request = URLRequest(url: aoURL.appendingPathComponent("refresh"))
        request.httpMethod = "POST"
        request.timeoutInterval = 20
        _ = try? await poolSession.data(for: request)
    }

    func setAutoRefresh(_ enabled: Bool) {
        guard !togglingAutoRefresh else { return }
        togglingAutoRefresh = true
        let daemon = FileManager.default.isExecutableFile(atPath: Self.daemonPath)
        let args = ["auto-refresh", enabled ? "on" : "off"]
        Task { @MainActor in
            defer { self.togglingAutoRefresh = false; self.refresh() }
            let primary = daemon ? Self.daemonPath : Self.bridgePath
            guard (try? await CommandRunner.run([primary] + args, timeoutSec: 20)) != nil else { return }
            self.autoRefreshEnabled = enabled
            if daemon && self.aoAvailable {
                _ = try? await CommandRunner.run([Self.bridgePath] + args, timeoutSec: 20)
            }
        }
    }

    // MARK: - Local snapshots

    private func hasAccountRegistryOrQuarantine() -> Bool {
        let root = quotaURL.deletingLastPathComponent()
        let files = FileManager.default
        let names = (try? files.contentsOfDirectory(atPath: root.path)) ?? []
        if names.contains(where: { $0.hasPrefix("quota-snapshot.corrupt-") && $0.hasSuffix(".json") }) {
            return true
        }
        let accounts = root.appendingPathComponent("accounts")
        let providers = (try? files.contentsOfDirectory(at: accounts, includingPropertiesForKeys: nil)) ?? []
        return providers.contains { files.fileExists(atPath: $0.appendingPathComponent("local-registry.json").path) }
    }

    private func loadWidgetSnapshot() {
        let url = snapshotURL
        let manualURL = manualSnapshotURL
        snapshotQueue.async { [weak self] in
            guard let self else { return }
            func readRoot(_ u: URL) -> [String: Any]? {
                guard let data = try? Data(contentsOf: u),
                      let obj = try? JSONSerialization.jsonObject(with: data),
                      let root = obj as? [String: Any] else { return nil }
                return root
            }
            if let root = readRoot(self.quotaURL), root["schema_version"] as? Int == 2,
               root["channels"] is [Any] {
                let parsed = self.accountViews.project(QuotaSnapshotV2Parser.parse(root))
                DispatchQueue.main.async {
                    if self.widget?.autoRefreshEnabled == nil { self.startFileWatch() }
                    self.widget = parsed
                    if !self.togglingAutoRefresh { self.autoRefreshEnabled = parsed.autoRefreshEnabled ?? true }
                    self.lastUpdated = Date()
                }
                return
            }
            let hasMarkers = self.hasAccountRegistryOrQuarantine()
            let revoked = DispatchQueue.main.sync {
                guard hasMarkers || self.lastSnapshotHadAccounts else { return false }
                if self.widget != nil { self.widget = nil }
                return true
            }
            if revoked { return }
            let native = url.flatMap(readRoot)
            let manual = manualURL.flatMap(readRoot)
            let roots = WidgetSnapshotParser.orderedRoots(native, manual)
            guard let root = roots.first else { return }
            let parsed = WidgetSnapshotParser.parse(root)
            let other = parsed.channels.contains(where: \.needsAntigravityBackup)
                ? roots.dropFirst().first.map { WidgetSnapshotParser.parse($0) } : nil
            DispatchQueue.main.async {
                self.widget = self.accountViews.project(parsed.preservingAntigravity(from: other, previous: self.widget))
                self.lastUpdated = Date()
            }
        }
    }

    private func startFileWatch() {
        fileSource?.cancel()
        manualFileSource?.cancel()
        if FileManager.default.fileExists(atPath: quotaURL.path) {
            fileSource = watchFile(quotaURL)
            manualFileSource = nil
        } else {
            fileSource = snapshotURL.flatMap(watchFile)
            manualFileSource = manualSnapshotURL.flatMap(watchFile)
        }
    }

    private func watchFile(_ url: URL) -> DispatchSourceFileSystemObject? {
        let fd = open(url.path, O_EVTONLY)
        guard fd >= 0 else { return nil }
        let source = DispatchSource.makeFileSystemObjectSource(
            fileDescriptor: fd,
            eventMask: [.write, .rename, .delete, .extend],
            queue: .main
        )
        source.setEventHandler { [weak self] in
            guard let self else { return }
            // file may have been replaced atomically; re-arm then reload
            self.startFileWatch()
            self.loadWidgetSnapshot()
        }
        source.setCancelHandler { close(fd) }
        source.resume()
        return source
    }

    var activeProviderRegistry: [DaemonProviderMeta] {
        let live = widget?.providerRegistry ?? []
        return live.isEmpty ? DaemonProviderMeta.builtInDefaults : live
    }

    var activeAccountProviders: [DaemonProviderMeta] {
        let ids = Set(widget?.channels.map(\.id) ?? [])
        return activeProviderRegistry.filter { $0.detected || !ids.isDisjoint(with: $0.channelIDs) }
    }

    private func providerID(for channel: ChannelQuota) -> String? {
        guard let key = DaemonProviderMeta.key(channel.id) else { return nil }
        return DaemonProviderMeta.canonical(key, in: activeProviderRegistry)
    }

    private func needsDirectoryRefresh(_ snapshot: WidgetSnapshot, previous: WidgetSnapshot?) -> Bool {
        guard let previous else { return true }
        var refresh = false
        for channel in snapshot.channels {
            guard let provider = providerID(for: channel) else { continue }
            let old = previous.channels.first { $0.id == channel.id }
            let unchanged = old?.accounts.elementsEqual(channel.accounts) {
                $0.id == $1.id && $0.name.alias == $1.name.alias
            }
            if unchanged != true {
                // A list started before a rename or membership change can no longer satisfy this read.
                pendingAccountReads.removeValue(forKey: provider)?.cancel()
                refresh = true
            } else if let key = channel.selectedKey,
                      cachedAccountDirectories[provider]?.members.contains(where: { $0.id == key && !$0.removed }) != true {
                refresh = true
            }
        }
        return refresh
    }

    func overviewAccount(for channel: ChannelQuota) -> OverviewAccount {
        let directory = providerID(for: channel).flatMap { cachedAccountDirectories[$0] }
        return OverviewAccount(channel: channel, directory: directory)
    }

    static func manualRefreshTimeout(
        settings: DaemonSettings,
        registry: [DaemonProviderMeta]
    ) -> TimeInterval {
        let active = registry.isEmpty ? DaemonProviderMeta.builtInDefaults : registry
        let maxChannelBudget = active.map { provider in
            let timeout = settings.timeouts[provider.id] ?? provider.defaultTimeout
            let retries = settings.retries[provider.id] ?? provider.defaultRetries
            return timeout * Double(retries + 1)
        }.max() ?? 0
        return min(max(maxChannelBudget + 30.0, 90.0), 360.0)
    }

    static func manualRefreshTimeout(
        store: DaemonConfigStore = DaemonConfigStore(),
        registry: [DaemonProviderMeta]
    ) -> TimeInterval {
        let settings = (try? store.load(registry: registry)) ?? .defaults(for: registry)
        return manualRefreshTimeout(settings: settings, registry: registry)
    }

    static func addAccountArguments(provider: String, directory: String, alias: String?) -> [String]? {
        let trimmedDir = directory.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !trimmedDir.isEmpty else { return nil }
        let expandedPath = (trimmedDir as NSString).expandingTildeInPath
        let flag: String
        switch provider {
        case "codex": flag = "--codex-home"
        case "antigravity": flag = "--gemini-dir"
        default: return nil
        }
        var args = ["accounts", "add", "--provider", provider, flag, expandedPath]
        if let trimmedAlias = alias?.trimmingCharacters(in: .whitespacesAndNewlines),
           !trimmedAlias.isEmpty,
           let safeAlias = AccountText.safe(trimmedAlias) {
            args += ["--alias", safeAlias]
        }
        return args
    }

    private static func loginArguments(provider: String, method: String, alias: String?) -> [String]? {
        guard provider == "codex" || provider == "antigravity" else { return nil }
        var args = ["accounts", "login", "--provider", provider, "--method", method]
        if let trimmedAlias = alias?.trimmingCharacters(in: .whitespacesAndNewlines),
           !trimmedAlias.isEmpty {
            guard let safeAlias = AccountText.safe(trimmedAlias) else { return nil }
            args += ["--alias", safeAlias]
        }
        return args
    }

    static func loginBrowserArguments(provider: String, alias: String?) -> [String]? {
        loginArguments(provider: provider, method: "browser", alias: alias)
    }

    static func loginTerminalArguments(provider: String, alias: String?) -> [String]? {
        loginArguments(provider: provider, method: "terminal", alias: alias)
    }

    static func removeAccountArguments(provider: String, key: String) -> [String] {
        ["accounts", "remove", "--provider", provider, "--account", key]
    }

    static func accountCommandTimeout(for arguments: [String]) -> TimeInterval {
        if arguments.count >= 2 && arguments[0] == "accounts" {
            if arguments[1] == "add" { return 330 }
            if arguments[1] == "login" {
                if let idx = arguments.firstIndex(of: "--method"),
                   idx + 1 < arguments.count,
                   arguments[idx + 1] == "terminal" {
                    return 15
                }
                return 330
            }
        }
        return 60
    }

    static func parseAccountErrorCode(stdout: Data, stderr: Data) -> String? {
        for data in [stdout, stderr] {
            guard !data.isEmpty,
                  let obj = try? JSONSerialization.jsonObject(with: data) as? [String: Any] else { continue }
            for field in ["accounts_error", "error"] {
                if let raw = obj[field] as? String {
                    let trimmed = raw.trimmingCharacters(in: .whitespacesAndNewlines)
                    if !trimmed.isEmpty { return trimmed }
                }
            }
        }
        return nil
    }

    private struct ProcessOutput {
        let status: Int32
        let stdout: Data
        let stderr: Data
        let timedOut: Bool
    }

    private final class ProcessTimeoutState: @unchecked Sendable {
        private let lock = NSLock()
        private var finished = false
        private(set) var timedOut = false

        func markTimedOutIfRunning() -> Bool {
            lock.lock()
            defer { lock.unlock() }
            guard !finished else { return false }
            timedOut = true
            return true
        }

        func markFinished() -> Bool {
            lock.lock()
            defer { lock.unlock() }
            finished = true
            return timedOut
        }
    }

    private final class ProcessResultBox: @unchecked Sendable {
        private let lock = NSLock()
        private var status: Int32 = -1
        private var stdout = Data()
        private var stderr = Data()

        func setStatus(_ value: Int32) {
            lock.lock(); status = value; lock.unlock()
        }
        func setStdout(_ value: Data) {
            lock.lock(); stdout = value; lock.unlock()
        }
        func setStderr(_ value: Data) {
            lock.lock(); stderr = value; lock.unlock()
        }
        func snapshot(timedOut: Bool) -> ProcessOutput {
            lock.lock()
            defer { lock.unlock() }
            return ProcessOutput(status: status, stdout: stdout, stderr: stderr, timedOut: timedOut)
        }
    }

    private final class ActiveLoginProcess: @unchecked Sendable {
        private let lock = NSLock()
        private var process: Process?
        private var cancelled = false

        func attach(_ proc: Process) -> Bool {
            lock.lock()
            defer { lock.unlock() }
            if cancelled { return false }
            process = proc
            return true
        }

        func cancel() {
            lock.lock()
            let proc = process
            cancelled = true
            lock.unlock()
            if let proc, proc.isRunning {
                proc.terminate()
            }
        }

        func wasCancelled() -> Bool {
            lock.lock()
            defer { lock.unlock() }
            return cancelled
        }

        func detach() {
            lock.lock()
            process = nil
            lock.unlock()
        }
    }

    private struct TerminalLoginLaunch: Decodable {
        let provider_id: String
        let launched: Bool?
        let accounts_error: String?
    }

    private func runAccountProcess(
        _ arguments: [String],
        timeoutSeconds: TimeInterval,
        cancelHandle: ActiveLoginProcess? = nil
    ) async throws -> ProcessOutput {
        let job = Process()
        job.executableURL = URL(fileURLWithPath: accountTool)
        job.arguments = arguments + ["--json"]
        let outPipe = Pipe()
        let errPipe = Pipe()
        job.standardInput = FileHandle.nullDevice
        job.standardOutput = outPipe
        job.standardError = errPipe

        if let cancelHandle, !cancelHandle.attach(job) {
            return ProcessOutput(status: -1, stdout: Data(), stderr: Data(), timedOut: false)
        }

        let group = DispatchGroup()
        let resultBox = ProcessResultBox()
        let timeoutState = ProcessTimeoutState()

        group.enter()
        job.terminationHandler = { proc in
            let _ = timeoutState.markFinished()
            resultBox.setStatus(proc.terminationStatus)
            group.leave()
        }

        do {
            try job.run()
        } catch {
            job.terminationHandler = nil
            cancelHandle?.detach()
            group.leave()
            throw error
        }

        let timeout = Task {
            try await Task.sleep(for: .seconds(timeoutSeconds))
            if timeoutState.markTimedOutIfRunning(), job.isRunning { job.terminate() }
        }

        group.enter()
        DispatchQueue.global(qos: .userInitiated).async {
            resultBox.setStdout((try? outPipe.fileHandleForReading.readToEnd()) ?? Data())
            group.leave()
        }

        group.enter()
        DispatchQueue.global(qos: .userInitiated).async {
            resultBox.setStderr((try? errPipe.fileHandleForReading.readToEnd()) ?? Data())
            group.leave()
        }

        return await withCheckedContinuation { continuation in
            group.notify(queue: .global(qos: .userInitiated)) {
                let timedOut = timeoutState.markFinished()
                timeout.cancel()
                cancelHandle?.detach()
                continuation.resume(returning: resultBox.snapshot(timedOut: timedOut))
            }
        }
    }

    // The full v2 snapshot may exceed the toolbox command card's 256 KiB text limit.
    private func accountJSON(_ arguments: [String]) async throws -> Data {
        let timeoutSeconds = arguments.first == "refresh-now"
            ? Self.manualRefreshTimeout(registry: activeProviderRegistry)
            : Self.accountCommandTimeout(for: arguments)
        let output = try await runAccountProcess(arguments, timeoutSeconds: timeoutSeconds)
        guard !output.timedOut, output.status == 0 else { throw CocoaError(.fileReadUnknown) }
        return output.stdout
    }

    @MainActor func accountDirectories(for providers: [DaemonProviderMeta]) async -> [AccountDirectory] {
        await withTaskGroup(of: AccountDirectory?.self) { group in
            for provider in providers {
                group.addTask {
                    guard !Task.isCancelled else { return nil }
                    return try? await self.accounts(provider: provider.id)
                }
            }
            var results: [String: AccountDirectory] = [:]
            for await directory in group {
                if let directory { results[directory.providerID] = directory }
            }
            return providers.compactMap { results[$0.id] }
        }
    }

    @MainActor func accounts(provider: String, alias: (key: String, name: String)? = nil) async throws -> AccountDirectory {
        // Opening the panel during prewarming shares the same list process.
        if alias == nil, let pending = pendingAccountReads[provider] { return try await pending.value }
        var args = ["accounts", alias == nil ? "list" : "alias", "--provider", provider]
        if let alias { args += ["--account", alias.key, "--alias", alias.name] }
        let read = Task {
            let result = try JSONDecoder().decode(AccountDirectory.self, from: await self.accountJSON(args))
            guard result.providerID == provider else { throw CocoaError(.fileReadCorruptFile) }
            try Task.checkCancellation()
            self.cacheDirectory(result, afterWrite: alias != nil)
            return result
        }
        if alias == nil { pendingAccountReads[provider] = read }
        defer {
            if pendingAccountReads[provider] == read { pendingAccountReads[provider] = nil }
        }
        return try await read.value
    }

    @MainActor private func cacheDirectory(_ directory: AccountDirectory, afterWrite: Bool) {
        if afterWrite {
            pendingAccountReads.removeValue(forKey: directory.providerID)?.cancel()
        }
        if cachedAccountDirectories[directory.providerID] != directory {
            cachedAccountDirectories[directory.providerID] = directory
        }
    }

    func addAccount(provider: String, directory: String, alias: String?) async throws -> AccountDirectory {
        guard let args = Self.addAccountArguments(provider: provider, directory: directory, alias: alias) else {
            let code = (provider == "codex" || provider == "antigravity") ? "invalid_path" : "unsupported"
            throw AccountOperationError.from(code: code, isAdd: true)
        }
        return try await performAccountMutation(provider: provider, arguments: args, isAdd: true)
    }

    private func acquireActiveLogin(_ handle: ActiveLoginProcess) -> Bool {
        activeLoginLock.withLock {
            guard activeLoginHandle == nil else { return false }
            activeLoginHandle = handle
            return true
        }
    }

    private func releaseActiveLogin(_ handle: ActiveLoginProcess) {
        activeLoginLock.withLock {
            if activeLoginHandle === handle { activeLoginHandle = nil }
        }
    }

    func cancelBrowserLogin() {
        let handle = activeLoginLock.withLock { activeLoginHandle }
        handle?.cancel()
    }

    func loginAccountBrowser(provider: String, alias: String?) async throws -> AccountDirectory {
        guard let args = Self.loginBrowserArguments(provider: provider, alias: alias) else {
            let code = (provider == "codex" || provider == "antigravity") ? "invalid_alias" : "unsupported"
            throw AccountOperationError.from(code: code, isAdd: true)
        }
        let handle = ActiveLoginProcess()
        guard acquireActiveLogin(handle) else {
            throw AccountOperationError.from(code: "locked", isAdd: true)
        }
        defer { releaseActiveLogin(handle) }
        return try await performAccountMutation(provider: provider, arguments: args, isAdd: true, cancelHandle: handle)
    }

    @discardableResult
    func loginAccountTerminal(provider: String, alias: String?) async throws -> Bool {
        guard let args = Self.loginTerminalArguments(provider: provider, alias: alias) else {
            let code = (provider == "codex" || provider == "antigravity") ? "invalid_alias" : "unsupported"
            throw AccountOperationError.from(code: code, isAdd: true)
        }
        let timeoutSeconds = Self.accountCommandTimeout(for: args)
        let output: ProcessOutput
        do {
            output = try await runAccountProcess(args, timeoutSeconds: timeoutSeconds)
        } catch {
            throw AccountOperationError.from(code: "source_missing", isAdd: true)
        }
        if output.timedOut {
            throw AccountOperationError.from(code: "timeout", isAdd: true)
        }
        if let code = Self.parseAccountErrorCode(stdout: output.stdout, stderr: output.stderr) {
            throw AccountOperationError.from(code: code, isAdd: true)
        }
        guard output.status == 0 else {
            throw AccountOperationError.from(code: "launch_failed", isAdd: true)
        }
        guard let launch = try? JSONDecoder().decode(TerminalLoginLaunch.self, from: output.stdout),
              launch.provider_id == provider,
              launch.launched == true else {
            throw AccountOperationError.from(code: "launch_failed", isAdd: true)
        }
        if let error = launch.accounts_error, !error.isEmpty {
            throw AccountOperationError.from(code: error, isAdd: true)
        }
        return true
    }

    func removeAccount(provider: String, key: String) async throws -> AccountDirectory {
        guard AccountText.key(key) != nil else {
            throw AccountOperationError.from(code: "account_missing", isAdd: false)
        }
        let args = Self.removeAccountArguments(provider: provider, key: key)
        return try await performAccountMutation(provider: provider, arguments: args, isAdd: false)
    }

    private func performAccountMutation(
        provider: String,
        arguments: [String],
        isAdd: Bool,
        cancelHandle: ActiveLoginProcess? = nil
    ) async throws -> AccountDirectory {
        let timeoutSeconds = Self.accountCommandTimeout(for: arguments)
        let output: ProcessOutput
        do {
            output = try await runAccountProcess(arguments, timeoutSeconds: timeoutSeconds, cancelHandle: cancelHandle)
        } catch {
            if cancelHandle?.wasCancelled() == true {
                throw AccountOperationError.from(code: "login_cancelled", isAdd: true)
            }
            throw AccountOperationError.from(code: "source_missing", isAdd: isAdd)
        }
        if cancelHandle?.wasCancelled() == true {
            throw AccountOperationError.from(code: "login_cancelled", isAdd: true)
        }
        if output.timedOut {
            throw AccountOperationError.from(code: "timeout", isAdd: isAdd)
        }
        if let code = Self.parseAccountErrorCode(stdout: output.stdout, stderr: output.stderr) {
            throw AccountOperationError.from(code: code, isAdd: isAdd)
        }
        guard output.status == 0 else {
            throw AccountOperationError.from(code: nil, isAdd: isAdd)
        }
        guard let result = try? JSONDecoder().decode(AccountDirectory.self, from: output.stdout),
              result.providerID == provider else {
            throw AccountOperationError.from(code: "parse", isAdd: isAdd)
        }
        if let error = result.error, !error.isEmpty {
            throw AccountOperationError.from(code: error, isAdd: isAdd)
        }
        await cacheDirectory(result, afterWrite: true)
        loadWidgetSnapshot()
        return result
    }

    @MainActor func selectAccount(_ key: String, channel: String) {
        guard widget?.channels.first(where: { $0.id == channel })?.accounts.contains(where: { $0.id == key && !$0.removed }) == true else { return }
        selectAccount(key, channels: [channel])
    }

    @MainActor func cycleAccount(channels channelIDs: [String], step: Int) {
        guard let first = channelIDs.first, let channel = widget?.channels.first(where: { $0.id == first }) else { return }
        let accounts = channel.accounts.filter { !$0.removed }
        let count = accounts.count
        guard count > 1 else { return }
        let index = accounts.firstIndex { $0.id == channel.selectedKey } ?? 0
        let next = accounts[(index + step % count + count) % count].id
        selectAccount(next, channels: channelIDs)
    }

    @MainActor private func selectAccount(_ key: String, channels: [String]) {
        for channel in channels {
            do {
                try accountViews.select(key, channel: channel)
                accountErrors[channel, default: [:]][key] = nil
            } catch { accountErrors[channel, default: [:]][key] = "保存账号选择失败" }
        }
        loadWidgetSnapshot()
    }

    @MainActor func refreshAccount(_ key: String, channel: String) async {
        guard !manualRefreshing, updatingAccount == nil else { return }
        updatingAccount = channel
        defer { updatingAccount = nil }
        do {
            let data = try await accountJSON(["refresh-now", "--provider", channel, "--account", key])
            guard let root = try JSONSerialization.jsonObject(with: data) as? [String: Any],
                  root["schema_version"] as? Int == 2 else { throw CocoaError(.fileReadCorruptFile) }
            let snapshot = QuotaSnapshotV2Parser.parse(root)
            guard snapshot.channels.first(where: { $0.id == channel })?.accounts.contains(where: { $0.id == key && !$0.removed }) == true
            else { throw CocoaError(.fileReadCorruptFile) }
            widget = accountViews.project(snapshot)
            accountErrors[channel, default: [:]][key] = nil
            lastUpdated = Date()
        } catch {
            accountErrors[channel, default: [:]][key] = "指定账号更新失败，请重试"
            loadWidgetSnapshot()
        }
    }

    // MARK: - Streaming manual refresh

    func refreshNow() {
        loadWidgetSnapshot()
        loadAOSnapshot()
        guard !manualRefreshing else { return }
        manualRefreshing = true
        refreshDone = 0
        let registry = activeProviderRegistry
        let timeoutSeconds = Self.manualRefreshTimeout(registry: registry)
        refreshTotal = registry.count
        pendingChannels = Set(registry.flatMap(\.channelIDs))
        let daemon = FileManager.default.isExecutableFile(atPath: Self.daemonPath)
        let tool = daemon ? Self.daemonPath : Self.bridgePath
        Task { @MainActor in
            defer {
                self.manualRefreshing = false
                self.pendingChannels = []
                self.refresh()
            }
            let proc = Process()
            proc.executableURL = URL(fileURLWithPath: tool)
            proc.arguments = ["refresh-now", "--stream"]
            let home = NSHomeDirectory()
            proc.environment = ["HOME": home, "LANG": "en_US.UTF-8",
                                "PATH": home + "/.local/bin:/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin"]
            proc.standardInput = FileHandle.nullDevice
            proc.standardError = FileHandle.nullDevice
            let pipe = Pipe()
            proc.standardOutput = pipe
            do {
                try proc.run()
                let timeout = Task { @MainActor in
                    try await Task.sleep(for: .seconds(timeoutSeconds))
                    if proc.isRunning { proc.terminate() }
                }
                defer { timeout.cancel(); try? pipe.fileHandleForReading.close() }
                var completed = false
                for try await line in pipe.fileHandleForReading.bytes.lines {
                    guard let event = RefreshStreamParser.parse(line: line) else { continue }
                    if event.reloadsAOOnly { self.loadAOSnapshot(); continue }
                    switch event.event {
                    case "start", "provider", "done":
                        if let total = event.total { self.refreshTotal = total }
                        if let done = event.done { self.refreshDone = done }
                        else if event.event == "provider" { self.refreshDone += 1 }
                        if let pending = event.pending {
                            self.pendingChannels = RefreshStreamParser.pendingChannelIDs(fromProviders: pending, registry: registry)
                        } else if let provider = event.provider {
                            self.pendingChannels.subtract(RefreshStreamParser.channelIDs(forProvider: provider, registry: registry))
                        }
                        if event.event == "provider" { self.loadWidgetSnapshot() }
                        if event.event == "done" { completed = event.ok != false }
                    default: continue
                    }
                }
                if daemon && completed && self.aoAvailable {
                    await self.refreshBridgeSnapshot()
                }
            } catch {
                if proc.isRunning { proc.terminate() }
            }
        }
    }

    // MARK: - AO bridge

    private var poolsURL: URL { aoURL.deletingLastPathComponent().appendingPathComponent("pools") }

    @MainActor func loadPools() async {
        let generation = poolGeneration
        let loaded = await fetchPools(poolsURL)
        if generation == poolGeneration { pools = loaded }
    }

    private func fetchPools(_ url: URL) async -> AOPoolsPayload? {
        do {
            var request = URLRequest(url: url)
            request.timeoutInterval = 2
            let (data, response) = try await poolSession.data(for: request)
            guard (response as? HTTPURLResponse)?.statusCode == 200 else { return nil }
            let result = try JSONDecoder().decode(AOPoolsPayload.self, from: data)
            return result.ok ? result : nil
        } catch { return nil }
    }

    func customCapability(channel: String, model: String) async -> AOModelCapability? {
        let url = poolsURL.appending(queryItems: [URLQueryItem(name: "channel", value: channel),
                                                  URLQueryItem(name: "model", value: model)])
        return await fetchPools(url)?.capability(channel, model)
    }

    private struct PoolResponse: Decodable {
        let ok: Bool
        let error: String?
        let pools: AOPoolsPayload?
    }

    @MainActor func updatePoolEntry(_ change: AOPoolChange) async -> String? {
        guard let pools, change.revision == pools.revision else { return "模型池已更改，请刷新后重试" }
        let mismatch = "模型池与路由预览的配置来源不一致，未保存"
        guard pools.poolsPath == change.pools_path else { return mismatch }
        if let reason = pools.pinError(channel: change.channel ?? "", account: change.account) { return reason }
        if change.action == "update", change.account == nil,
           let row = pools.roles[change.role]?.first(where: { $0.index == change.index }),
           let key = row.account, key != "default",
           let reason = pools.pinError(channel: row.channel, account: key) {
            guard row.enabled, change.enabled == false, change.channel == nil, change.model == nil,
                  change.weight == nil, change.effort == nil, change.fast == nil else { return reason }
        }
        // A source mismatch response deliberately omits the path. Never reuse a previous probe.
        do {
            let (data, response) = try await session.data(from: aoURL)
            guard (response as? HTTPURLResponse)?.statusCode == 200,
                  let root = try JSONSerialization.jsonObject(with: data) as? [String: Any],
                  root["error"] as? String == nil else { return mismatch }
            if pools.requiresSource || root["pools_path"] != nil || root["pools_revision"] != nil {
                guard let path = pools.poolsPath, !path.isEmpty, path == root["pools_path"] as? String,
                      let revision = pools.revision, !revision.isEmpty else { return mismatch }
                for field in ["pools_revision", "revision"] where root[field] != nil {
                    guard root[field] as? String == revision else { return "模型池已更改，请刷新后重试" }
                }
            }
            guard let current = self.pools, current.revision == change.revision,
                  current.poolsPath == change.pools_path else { return "模型池已更改，请刷新后重试" }
            if let reason = current.pinError(channel: change.channel ?? "", account: change.account) { return reason }
        } catch {
            return "无法核对模型池来源，未保存"
        }
        do {
            var request = URLRequest(url: poolsURL.appendingPathComponent("update"))
            request.httpMethod = "POST"
            request.setValue("application/json", forHTTPHeaderField: "Content-Type")
            request.httpBody = try JSONEncoder().encode(change)
            let (data, response) = try await poolSession.data(for: request)
            let status = (response as? HTTPURLResponse)?.statusCode
            if status == 404 { self.pools = nil; return "当前桥接不支持编辑，未保存" }
            let result = try JSONDecoder().decode(PoolResponse.self, from: data)
            guard status == 200, result.ok, let updated = result.pools else {
                return result.error ?? "模型池更新失败"
            }
            guard updated.ok, updated.poolsPath == change.pools_path,
                  !pools.requiresSource || updated.revision?.isEmpty == false else {
                return "未确认保存结果，请刷新后检查"
            }
            poolGeneration += 1
            self.pools = updated
            loadAOSnapshot()
            return nil
        } catch {
            return "未确认保存结果，请刷新后检查"
        }
    }

    func loadAOSnapshot() {
        // Callers run on the main thread. Coalesce updates that arrive during a probe.
        guard !loadingAOSnapshot else {
            needsAOSnapshotReload = true
            return
        }
        loadingAOSnapshot = true
        let refreshPacing = needsPacingRefresh
        needsPacingRefresh = false
        Task { @MainActor [weak self] in
            guard let self else { return }
            defer {
                self.loadingAOSnapshot = false
                if self.needsAOSnapshotReload {
                    self.needsAOSnapshotReload = false
                    self.loadAOSnapshot()
                }
            }
            if refreshPacing { await self.refreshBridgeSnapshot() }
            do {
                let health = self.aoURL.deletingLastPathComponent().deletingLastPathComponent()
                    .appendingPathComponent("health")
                var probe = URLRequest(url: health)
                probe.timeoutInterval = 1.5
                let (_, result) = try await self.session.data(for: probe)
                guard let code = (result as? HTTPURLResponse)?.statusCode, (200..<300).contains(code) else {
                    throw URLError(.badServerResponse)
                }
                self.aoAvailable = true
                let settings = PacingConfigStore.read(from: self.pacingConfigURL)
                if self.pacingSettings != settings { self.pacingSettings = settings }
                let (data, response) = try await self.session.data(from: self.aoURL)
                guard let http = response as? HTTPURLResponse, (200..<300).contains(http.statusCode) else {
                    throw URLError(.badServerResponse)
                }
                let obj = try JSONSerialization.jsonObject(with: data)
                guard let root = obj as? [String: Any] else { throw URLError(.cannotParseResponse) }
                let parsed = AOSnapshotParser.parse(root)
                self.ao = parsed
                self.recordAOResult(success: true)
                await self.loadPools()
                if self.widget?.autoRefreshEnabled == nil && !self.togglingAutoRefresh {
                    self.autoRefreshEnabled = parsed.autoRefreshEnabled
                }
            } catch {
                self.pools = nil
                self.aoAvailable = false
                self.ao = nil
                self.recordAOResult(success: false)
            }
        }
    }

    private func recordAOResult(success: Bool) {
        let online = aoHealth.record(success: success)
        if aoOnline != online { aoOnline = online }
    }
}
