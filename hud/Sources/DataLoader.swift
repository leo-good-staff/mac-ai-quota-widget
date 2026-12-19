import Foundation

/// Prefer the standalone snapshot. The bridge is optional and only owns routing in v2.
final class DataLoader: ObservableObject {
    @Published private(set) var widget: WidgetSnapshot?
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
    private let quotaURL: URL
    private let snapshotURL: URL?
    private let manualSnapshotURL: URL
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
        quotaURL: URL = FileManager.default.homeDirectoryForCurrentUser
            .appendingPathComponent(".config/ai-quota-hud/quota-snapshot.json"),
        snapshotURL: URL? = nil,
        manualSnapshotURL: URL = FileManager.default.homeDirectoryForCurrentUser
            .appendingPathComponent(".ao/state/quota-bridge/manual-widget-snapshot.json"),
        aoURL: URL = URL(string: "http://127.0.0.1:17786/v1/snapshot")!,
        pacingConfigURL: URL = PacingConfigStore.defaultURL,
        injectedSession: URLSession? = nil
    ) {
        self.quotaURL = quotaURL
        self.snapshotURL = snapshotURL
        self.manualSnapshotURL = manualSnapshotURL
        self.aoURL = aoURL
        self.pacingConfigURL = pacingConfigURL
        let config = URLSessionConfiguration.ephemeral
        config.connectionProxyDictionary = [:] // never go through a system proxy
        config.timeoutIntervalForRequest = 4
        config.timeoutIntervalForResource = 6
        config.requestCachePolicy = .reloadIgnoringLocalCacheData
        self.session = injectedSession ?? URLSession(configuration: config)
        config.timeoutIntervalForRequest = 10
        config.timeoutIntervalForResource = 12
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
        _ = try? await session.data(for: request)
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
                let parsed = QuotaSnapshotV2Parser.parse(root)
                DispatchQueue.main.async {
                    if self.widget?.autoRefreshEnabled == nil { self.startFileWatch() }
                    self.widget = parsed
                    if !self.togglingAutoRefresh { self.autoRefreshEnabled = parsed.autoRefreshEnabled ?? true }
                    self.lastUpdated = Date()
                }
                return
            }
            let native = url.flatMap(readRoot)
            let manual = readRoot(manualURL)
            let roots = WidgetSnapshotParser.orderedRoots(native, manual)
            guard let root = roots.first else {
                return // keep previous data on transient read failure
            }
            let parsed = WidgetSnapshotParser.parse(root)
            let other = parsed.channels.contains(where: \.needsAntigravityBackup)
                ? roots.dropFirst().first.map { WidgetSnapshotParser.parse($0) } : nil
            DispatchQueue.main.async {
                self.widget = parsed.preservingAntigravity(from: other, previous: self.widget)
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
            manualFileSource = watchFile(manualSnapshotURL)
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

    // MARK: - Streaming manual refresh

    func refreshNow() {
        loadWidgetSnapshot()
        loadAOSnapshot()
        guard !manualRefreshing else { return }
        manualRefreshing = true
        refreshDone = 0
        let live = widget?.providerRegistry ?? []
        let registry = live.isEmpty ? DaemonProviderMeta.builtInDefaults : live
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
                    try await Task.sleep(for: .seconds(60))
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
        do {
            var request = URLRequest(url: poolsURL.appendingPathComponent("update"))
            request.httpMethod = "POST"
            request.setValue("application/json", forHTTPHeaderField: "Content-Type")
            request.httpBody = try JSONEncoder().encode(change)
            let (data, response) = try await poolSession.data(for: request)
            let status = (response as? HTTPURLResponse)?.statusCode
            if status == 404 { pools = nil; return nil }
            let result = try JSONDecoder().decode(PoolResponse.self, from: data)
            guard status == 200, result.ok, let updated = result.pools else {
                return result.error ?? "模型池更新失败"
            }
            poolGeneration += 1
            pools = updated
            loadAOSnapshot()
            return nil
        } catch {
            return "未确认保存结果，请刷新后检查"
        }
    }

    func loadAOSnapshot() {
        // Callers run on the main thread. Coalesce updates that arrive during a probe.
        let settings = PacingConfigStore.read(from: pacingConfigURL)
        if pacingSettings != settings { pacingSettings = settings }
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
