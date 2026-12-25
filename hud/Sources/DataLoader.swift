import Foundation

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
    @Published private var accountErrors: [String: [String: String]] = [:]
    func accountError(channel: String, key: String) -> String? {
        accountErrors[channel]?[key]
    }
    private let accountTool: String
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

    private var activeProviderRegistry: [DaemonProviderMeta] {
        let live = widget?.providerRegistry ?? []
        return live.isEmpty ? DaemonProviderMeta.builtInDefaults : live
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

    // The full v2 snapshot may exceed the toolbox command card's 256 KiB text limit.
    private func accountJSON(_ arguments: [String]) async throws -> Data {
        let job = Process()
        job.executableURL = URL(fileURLWithPath: accountTool)
        job.arguments = arguments + ["--json"]
        let pipe = Pipe()
        job.standardInput = FileHandle.nullDevice
        job.standardOutput = pipe
        job.standardError = FileHandle.nullDevice
        try job.run()
        let timeoutSeconds = arguments.first == "refresh-now"
            ? Self.manualRefreshTimeout(registry: activeProviderRegistry)
            : 60
        let timeout = Task {
            try await Task.sleep(for: .seconds(timeoutSeconds))
            if job.isRunning { job.terminate() }
        }
        defer { timeout.cancel() }
        let data = try pipe.fileHandleForReading.readToEnd()
        job.waitUntilExit()
        guard job.terminationStatus == 0, let data else { throw CocoaError(.fileReadUnknown) }
        return data
    }

    func accounts(provider: String, alias: (key: String, name: String)? = nil) async throws -> AccountDirectory {
        var args = ["accounts", alias == nil ? "list" : "alias", "--provider", provider]
        if let alias { args += ["--account", alias.key, "--alias", alias.name] }
        let result = try JSONDecoder().decode(AccountDirectory.self, from: await accountJSON(args))
        guard result.providerID == provider else { throw CocoaError(.fileReadCorruptFile) }
        return result
    }

    @MainActor func selectAccount(_ key: String, channel: String) {
        guard widget?.channels.first(where: { $0.id == channel })?.accounts.contains(where: { $0.id == key && !$0.removed }) == true else { return }
        do {
            try accountViews.select(key, channel: channel)
            accountErrors[channel, default: [:]][key] = nil
            loadWidgetSnapshot()
        } catch { accountErrors[channel, default: [:]][key] = "保存账号选择失败" }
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
