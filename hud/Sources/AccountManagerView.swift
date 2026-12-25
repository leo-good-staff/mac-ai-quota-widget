import AppKit
import SwiftUI

struct AccountMenuItems: View {
    @ObservedObject var loader: DataLoader
    let channel: ChannelQuota

    var body: some View {
        Text(channel.accountModeLabel)
        ForEach(channel.accounts) { item in
            let error = loader.accountError(channel: channel.id, key: item.id)
            let name = [item.name.label(among: channel.accounts.map(\.name)), item.summary, error]
                .compactMap { $0 }.joined(separator: " · ")
            Button { loader.selectAccount(item.id, channel: channel.id) } label: {
                if item.id == channel.selectedKey { Label(name, systemImage: "checkmark") }
                else { Text(name) }
            }
        }
        Divider()
        Button("更新此账号") {
            if let key = channel.selectedKey {
                Task { await loader.refreshAccount(key, channel: channel.id) }
            }
        }
        .disabled(channel.selectedKey == nil || loader.updatingAccount != nil || loader.manualRefreshing)
    }
}

extension View {
    @ViewBuilder func accountMenu(_ channels: [ChannelQuota], loader: DataLoader, state: HUDState?) -> some View {
        let available = channels.filter(\.hasAccountMenu)
        if let first = available.first {
            self.contextMenu {
                Menu("账号") {
                    if channels.count == 1 {
                        AccountMenuItems(loader: loader, channel: first)
                    } else {
                        ForEach(available, id: \.id) { channel in
                            Menu(channel.name) { AccountMenuItems(loader: loader, channel: channel) }
                        }
                    }
                }
                if let state {
                    Divider()
                    HUDContextMenu(loader: loader, state: state)
                }
            }
        } else { self }
    }
}

struct AccountManagerView: View {
    @ObservedObject var loader: DataLoader
    let onBack: () -> Void
    @State private var providers: [AccountDirectory] = []
    @State private var message: String?
    @State private var messageIsError = false
    @State private var editing: String?
    @State private var alias = ""
    @State private var addingProvider: String?
    @State private var newDirectory = ""
    @State private var newAlias = ""
    @State private var showAdvancedImport = false
    @State private var browserLoginProvider: String?
    @State private var waitingTerminalProvider: String?
    @State private var terminalBaselineKeys: Set<String> = []
    @State private var confirmingRemove: String?
    @State private var submittingAdd = false
    @State private var busy = false

    private var registry: [DaemonProviderMeta] {
        let live = loader.widget?.providerRegistry ?? []
        return live.isEmpty ? DaemonProviderMeta.builtInDefaults : live
    }

    private var activeProviders: [DaemonProviderMeta] {
        let ids = Set(loader.widget?.channels.map(\.id) ?? [])
        return registry.filter { $0.detected || !ids.isDisjoint(with: $0.channelIDs) }
    }

    private var widgetAccountSignature: [String] {
        (loader.widget?.channels ?? []).flatMap { channel in
            channel.accounts.map { "\(channel.id):\($0.id):\($0.isDefault)" }
        }
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 9) {
            HStack {
                Button(action: onBack) { Label("返回", systemImage: "chevron.left") }
                Spacer()
                Text("账号管理").fontWeight(.semibold)
                Spacer()
                Button("重新读取") { Task { await reload() } }.disabled(busy)
            }
            Text("切看不改变登录、默认账号或派单。").foregroundStyle(.secondary)
            if let message {
                Text(message)
                    .foregroundStyle(messageIsError ? Color.red : .secondary)
                    .fixedSize(horizontal: false, vertical: true)
            }
            ScrollView {
                LazyVStack(alignment: .leading, spacing: 12) {
                    ForEach(providers, id: \.providerID) { provider in
                        section(provider)
                    }
                }.padding(.trailing, 4)
            }.frame(height: 350)
        }
        .font(.system(size: 12)).controlSize(.small)
        .task(id: activeProviders.map(\.id)) { await reload() }
        .onChange(of: widgetAccountSignature) { _, _ in
            Task { await pollAccountsSilently() }
        }
        .task {
            while !Task.isCancelled {
                try? await Task.sleep(for: .seconds(2))
                guard !Task.isCancelled else { return }
                await pollAccountsSilently()
            }
        }
        .onDisappear {
            if browserLoginProvider != nil {
                loader.cancelBrowserLogin()
            }
        }
    }

    @MainActor private func reload() async {
        busy = true
        defer { busy = false }
        message = nil
        messageIsError = false
        editing = nil
        confirmingRemove = nil
        var results: [AccountDirectory] = []
        var unavailable: [String] = []
        for provider in activeProviders {
            guard !Task.isCancelled else { return }
            do { results.append(try await loader.accounts(provider: provider.id)) }
            catch { unavailable.append(provider.displayName) }
        }
        guard !Task.isCancelled else { return }
        providers = results
        if !unavailable.isEmpty {
            message = "暂时无法读取 " + unavailable.joined(separator: "、")
            messageIsError = true
        } else if results.isEmpty {
            message = "暂无已检测到的来源"
            messageIsError = false
        }
    }

    private func canAddRemove(_ provider: AccountDirectory) -> Bool {
        provider.quota.supports_add_remove == true &&
            (provider.providerID == "codex" || provider.providerID == "antigravity")
    }

    private func defaultDirectory(for providerID: String) -> String {
        providerID == "codex" ? "~/.codex" : "~/.gemini"
    }

    private func closeAddForm() {
        addingProvider = nil
        newDirectory = ""
        newAlias = ""
        showAdvancedImport = false
    }

    private func chooseDirectory(defaultPath: String) {
        let panel = NSOpenPanel()
        panel.canChooseDirectories = true
        panel.canChooseFiles = false
        panel.allowsMultipleSelection = false
        panel.showsHiddenFiles = true
        panel.message = "选择账号隔离目录"
        panel.prompt = "选择目录"
        panel.level = .modalPanel
        let expanded = (defaultPath.trimmingCharacters(in: .whitespacesAndNewlines) as NSString).expandingTildeInPath
        var isDir: ObjCBool = false
        if !expanded.isEmpty && FileManager.default.fileExists(atPath: expanded, isDirectory: &isDir) {
            panel.directoryURL = URL(
                fileURLWithPath: isDir.boolValue ? expanded : (expanded as NSString).deletingLastPathComponent,
                isDirectory: true
            )
        } else {
            panel.directoryURL = FileManager.default.homeDirectoryForCurrentUser
        }
        let previous = NSWorkspace.shared.frontmostApplication
        NSApp.activate(ignoringOtherApps: true)
        defer {
            if previous?.processIdentifier != ProcessInfo.processInfo.processIdentifier {
                previous?.activate()
            }
        }
        if panel.runModal() == .OK, let url = panel.url {
            newDirectory = url.path
        }
    }

    private func addAccountForm(for providerID: String) -> some View {
        let trimmedDir = newDirectory.trimmingCharacters(in: .whitespacesAndNewlines)
        let trimmedAlias = newAlias.trimmingCharacters(in: .whitespacesAndNewlines)
        let aliasInvalid = !trimmedAlias.isEmpty && AccountText.safe(trimmedAlias) == nil
        let loggingInBrowser = browserLoginProvider == providerID
        return VStack(alignment: .leading, spacing: 7) {
            TextField("别名（可选，如：工作号 / 个人号）", text: $newAlias)
                .textFieldStyle(.roundedBorder)
                .disabled(busy)
            if aliasInvalid {
                Text("别名仅支持字母、数字、空格及 .()-+/·")
                    .font(.system(size: 10)).foregroundStyle(.red)
            }
            if loggingInBrowser {
                HStack(spacing: 6) {
                    ProgressView().controlSize(.mini)
                    Text("已在浏览器打开登录页，完成授权后自动显示…")
                        .font(.system(size: 10)).foregroundStyle(.secondary)
                        .fixedSize(horizontal: false, vertical: true)
                    Spacer(minLength: 4)
                    Button("取消登录") { loader.cancelBrowserLogin() }
                }
            } else {
                HStack(spacing: 6) {
                    Button("网页登录") { Task { await submitBrowserLogin(providerID) } }
                        .buttonStyle(.borderedProminent)
                        .disabled(busy || aliasInvalid)
                    Button("终端登录") { Task { await submitTerminalLogin(providerID) } }
                        .help("适合复制链接到无痕或其他浏览器窗口登录第 2 个账号")
                        .disabled(busy || aliasInvalid)
                    Spacer()
                    Button("取消") { closeAddForm() }.disabled(busy)
                }
            }
            if showAdvancedImport {
                Divider()
                HStack(spacing: 6) {
                    TextField(defaultDirectory(for: providerID), text: $newDirectory)
                        .textFieldStyle(.roundedBorder)
                        .disabled(busy)
                    Button("选择目录…") {
                        chooseDirectory(defaultPath: trimmedDir.isEmpty ? defaultDirectory(for: providerID) : trimmedDir)
                    }
                    .disabled(busy)
                }
                if submittingAdd {
                    HStack(spacing: 5) {
                        ProgressView().controlSize(.mini)
                        Text("正在校验并登记账号，首次可能需要约 1 分钟…")
                            .font(.system(size: 10)).foregroundStyle(.secondary)
                            .fixedSize(horizontal: false, vertical: true)
                    }
                }
                HStack(spacing: 6) {
                    Button("收起目录导入") { showAdvancedImport = false }
                        .buttonStyle(.plain)
                        .font(.system(size: 10))
                        .foregroundStyle(.secondary)
                        .disabled(busy)
                    Spacer()
                    Button("确认添加") { Task { await submitAdd(providerID) } }
                        .disabled(busy || trimmedDir.isEmpty || aliasInvalid)
                }
            } else {
                Button("高级：导入已有配置目录…") {
                    if newDirectory.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty {
                        newDirectory = defaultDirectory(for: providerID)
                    }
                    showAdvancedImport = true
                }
                .buttonStyle(.plain)
                .font(.system(size: 10))
                .foregroundStyle(.secondary)
                .disabled(busy)
            }
        }
        .padding(7)
        .background(.primary.opacity(0.05), in: RoundedRectangle(cornerRadius: 9))
    }

    private func section(_ provider: AccountDirectory) -> some View {
        let meta = registry.first { $0.id == provider.providerID }
        let channels = loader.widget?.channels.filter { meta?.channelIDs.contains($0.id) == true } ?? []
        let registered = provider.members.filter { !$0.readonly }
        let isolationFailed = provider.error == "isolation_unverified" ||
            (!registered.isEmpty && provider.quota.isolation_verified == false)
        let mode = isolationFailed ? "逐号查看" : (channels.first?.accountModeLabel ?? provider.capability.label)
        let supportsAddRemove = canAddRemove(provider)
        return VStack(alignment: .leading, spacing: 6) {
            HStack(spacing: 6) {
                Text(meta?.displayName ?? provider.providerID).fontWeight(.semibold)
                Spacer(minLength: 4)
                Text(mode).foregroundStyle(.secondary).font(.system(size: 10)).lineLimit(1)
                if supportsAddRemove {
                    Button("+ 登录账号") {
                        if addingProvider == provider.providerID {
                            closeAddForm()
                        } else {
                            editing = nil
                            confirmingRemove = nil
                            message = nil
                            messageIsError = false
                            addingProvider = provider.providerID
                            newDirectory = ""
                            newAlias = ""
                            showAdvancedImport = false
                        }
                    }
                    .disabled(busy)
                }
            }
            Text(supportsAddRemove
                 ? "支持多账号隔离 · 点击「+ 登录账号」通过网页或终端授权"
                 : "当前仅支持单账号（由本地来源自动读取）")
                .font(.system(size: 10)).foregroundStyle(.secondary)
            if supportsAddRemove && waitingTerminalProvider == provider.providerID {
                HStack(spacing: 6) {
                    ProgressView().controlSize(.mini)
                    Text("已打开终端登录窗口，在终端完成授权后此处将自动刷新")
                        .font(.system(size: 10)).foregroundStyle(.secondary)
                        .fixedSize(horizontal: false, vertical: true)
                    Spacer(minLength: 4)
                    Button("关闭") {
                        waitingTerminalProvider = nil
                        terminalBaselineKeys = []
                    }
                }
                .padding(6)
                .background(.primary.opacity(0.045), in: RoundedRectangle(cornerRadius: 7))
            }
            if supportsAddRemove && addingProvider == provider.providerID {
                addAccountForm(for: provider.providerID)
            }
            if isolationFailed { Text("隔离未证") }
            else if provider.failed { Text("账号列表异常，请重试") }
            else if provider.members.isEmpty && !provider.standalone && channels.isEmpty { Text("暂无账号") }
            ForEach(provider.members) { member in
                memberRow(member, provider: provider, channels: channels)
            }
        }
    }

    private func memberTitle(_ member: AccountDirectory.Member, peers: [AccountName]) -> String {
        if let alias = member.name.alias, !alias.isEmpty { return alias }
        if let email = member.email { return email }
        if member.readonly && member.id == "default" { return "本机当前账号" }
        return member.name.label(among: peers)
    }

    private func memberSubtitle(_ member: AccountDirectory.Member) -> String? {
        guard let source = member.sourceLabel else { return nil }
        if let alias = member.name.alias, !alias.isEmpty, let email = member.email {
            return email + " · " + source
        }
        return "来源：" + source
    }

    private func planBadge(_ text: String) -> some View {
        Text(text)
            .font(.system(size: 10, weight: .medium))
            .padding(.horizontal, 6)
            .padding(.vertical, 1)
            .background(.primary.opacity(0.09), in: Capsule())
    }

    private func memberRow(_ member: AccountDirectory.Member, provider: AccountDirectory,
                           channels: [ChannelQuota]) -> some View {
        let id = provider.providerID + "/" + member.id
        let peers = provider.members.map(\.name)
        let title = memberTitle(member, peers: peers)
        let supportsAddRemove = canAddRemove(provider)
        return VStack(alignment: .leading, spacing: 6) {
            HStack(spacing: 5) {
                if editing == id {
                    TextField("别名", text: $alias)
                    Button("取消") { editing = nil }
                    Button("保存") { Task { await save(provider.providerID, key: member.id) } }
                        .disabled(!alias.isEmpty && AccountText.safe(alias) == nil)
                } else if confirmingRemove == id {
                    Text(title).fontWeight(.medium).truncationMode(.middle).help(title)
                    Spacer(minLength: 2)
                    Button("确认移除", role: .destructive) {
                        Task { await remove(provider.providerID, key: member.id) }
                    }
                    Button("取消") { confirmingRemove = nil }
                } else {
                    Text(title).fontWeight(.medium).truncationMode(.middle).help(title)
                    if let plan = member.plan { planBadge(plan) }
                    if let org = member.name.organization { Text(org).foregroundStyle(.secondary) }
                    if member.removed { Text("已移除").foregroundStyle(.secondary) }
                    else if member.is_default == true { Text("默认").foregroundStyle(.secondary) }
                    Spacer(minLength: 2)
                    if member.showsWriteActions {
                        Button("别名") {
                            confirmingRemove = nil
                            closeAddForm()
                            alias = member.name.alias ?? ""
                            editing = id
                        }
                        .help("本地来源 · " + member.id)
                        if supportsAddRemove && !member.removed {
                            Button("移除") {
                                editing = nil
                                closeAddForm()
                                confirmingRemove = id
                            }
                        }
                    }
                }
            }.lineLimit(1).disabled(busy)
            if let subtitle = memberSubtitle(member) {
                Text(subtitle).font(.system(size: 10)).foregroundStyle(.secondary).lineLimit(1)
            }
            HStack(spacing: 6) {
                ForEach(channels, id: \.id) { channel in
                    let item = member.removed ? nil : channel.accounts.first { $0.id == member.id }
                    let fallback = item == nil && channel.showsLiveFallback(for: member.id, removed: member.removed)
                    let selected = !member.removed && channel.selectedKey == member.id
                    VStack(alignment: .leading, spacing: 3) {
                        HStack(spacing: 4) {
                            Text(channel.name).lineLimit(1)
                            Spacer(minLength: 0)
                            Text(member.removed ? "已移除"
                                 : (item?.summary ?? (fallback ? channel.periodSummary : "未知")))
                                .monospacedDigit()
                                .help([item?.reading.detailTooltip ?? (fallback ? channel.detailTooltip : nil),
                                       item?.updatedAt.map { ParserUtil.headerTimestamp($0) },
                                       item?.round.map { "第 " + String($0) + " 轮" }].compactMap { $0 }.joined(separator: " · "))
                        }
                        HStack(spacing: 5) {
                            if fallback {
                                Text("当前使用中").foregroundStyle(.secondary)
                                Button("更新") { loader.refreshNow() }
                                    .disabled(loader.updatingAccount != nil || loader.manualRefreshing)
                            } else {
                                Button(selected ? "正在查看" : "切看") { loader.selectAccount(member.id, channel: channel.id) }
                                    .disabled(selected || item == nil)
                                Button("更新") { Task { await loader.refreshAccount(member.id, channel: channel.id) } }
                                    .disabled(loader.updatingAccount != nil || loader.manualRefreshing)
                            }
                        }
                        .disabled(member.removed)
                        if let error = loader.accountError(channel: channel.id, key: member.id) { Text(error).foregroundStyle(.secondary) }
                    }
                    .frame(maxWidth: .infinity, alignment: .leading)
                    .padding(5).background((selected ? Color.accentColor : .primary).opacity(0.07), in: RoundedRectangle(cornerRadius: 6))
                }
            }.font(.system(size: 10))
        }
        .padding(7).background(.primary.opacity(0.045), in: RoundedRectangle(cornerRadius: 9))
    }

    @MainActor private func save(_ provider: String, key: String) async {
        busy = true
        defer { busy = false }
        do {
            let updated = try await loader.accounts(provider: provider, alias: (key, alias))
            guard !updated.failed, let index = providers.firstIndex(where: { $0.providerID == provider }) else {
                throw CocoaError(.fileReadCorruptFile)
            }
            providers[index] = updated
            editing = nil
            message = nil
            messageIsError = false
            await reloadDirectory(provider)
        } catch {
            message = "别名未确认保存，请重新读取后检查"
            messageIsError = true
        }
    }

    /// Write responses stay free of identity fields by contract; re-read the read-only listing.
    @MainActor private func reloadDirectory(_ providerID: String) async {
        guard !Task.isCancelled else { return }
        let fresh = try? await loader.accounts(provider: providerID)
        providers = AccountDirectoryRefresh.merged(providers, fresh: fresh, providerID: providerID)
    }

    @MainActor private func pollAccountsSilently() async {
        guard !Task.isCancelled, !busy, editing == nil, confirmingRemove == nil else { return }
        let targets = activeProviders
        guard !targets.isEmpty else { return }
        var updated: [AccountDirectory] = []
        for provider in targets {
            guard !Task.isCancelled else { return }
            if let dir = try? await loader.accounts(provider: provider.id) {
                updated.append(dir)
            }
        }
        guard !Task.isCancelled, !busy, editing == nil, confirmingRemove == nil, !updated.isEmpty else { return }
        let updatedByProvider = Dictionary(uniqueKeysWithValues: updated.map { ($0.providerID, $0) })
        let previousByProvider = Dictionary(uniqueKeysWithValues: providers.map { ($0.providerID, $0) })
        var merged = providers
        var listChanged = false
        var refreshedSnapshot = false
        for dir in updated {
            let newSig = dir.members.map(\.signature)
            let oldSig = previousByProvider[dir.providerID]?.members.map(\.signature)
            if oldSig != newSig {
                listChanged = true
                if let index = merged.firstIndex(where: { $0.providerID == dir.providerID }) {
                    merged[index] = dir
                } else {
                    merged.append(dir)
                }
            }
            let newKeys = Set(dir.members.map(\.id))
            if waitingTerminalProvider == dir.providerID && newKeys != terminalBaselineKeys {
                waitingTerminalProvider = nil
                terminalBaselineKeys = []
                message = "已检测到新账号并自动刷新"
                messageIsError = false
                refreshedSnapshot = true
            }
        }
        // Only drop providers when every active provider responded cleanly.
        if updated.count == targets.count {
            let targetIDs = Set(targets.map(\.id))
            if merged.contains(where: { !targetIDs.contains($0.providerID) }) {
                merged = targets.compactMap { updatedByProvider[$0.id] }
                listChanged = true
            }
        }
        if listChanged {
            providers = merged
            if refreshedSnapshot || waitingTerminalProvider == nil {
                loader.refresh()
            }
        }
    }

    @MainActor private func submitBrowserLogin(_ providerID: String) async {
        guard !busy else { return }
        busy = true
        browserLoginProvider = providerID
        waitingTerminalProvider = nil
        terminalBaselineKeys = []
        message = nil
        messageIsError = false
        defer {
            browserLoginProvider = nil
            busy = false
        }
        let trimmedAlias = newAlias.trimmingCharacters(in: .whitespacesAndNewlines)
        do {
            let updated = try await loader.loginAccountBrowser(
                provider: providerID,
                alias: trimmedAlias.isEmpty ? nil : trimmedAlias
            )
            if let index = providers.firstIndex(where: { $0.providerID == providerID }) {
                providers[index] = updated
            }
            closeAddForm()
            message = "账号登录并登记成功"
            messageIsError = false
            await reloadDirectory(providerID)
        } catch {
            message = error.localizedDescription
            messageIsError = true
        }
    }

    @MainActor private func submitTerminalLogin(_ providerID: String) async {
        guard !busy else { return }
        busy = true
        message = nil
        messageIsError = false
        defer { busy = false }
        let trimmedAlias = newAlias.trimmingCharacters(in: .whitespacesAndNewlines)
        let baseline = Set(providers.first(where: { $0.providerID == providerID })?.members.map(\.id) ?? [])
        do {
            _ = try await loader.loginAccountTerminal(
                provider: providerID,
                alias: trimmedAlias.isEmpty ? nil : trimmedAlias
            )
            terminalBaselineKeys = baseline
            waitingTerminalProvider = providerID
            closeAddForm()
        } catch {
            message = error.localizedDescription
            messageIsError = true
        }
    }

    @MainActor private func submitAdd(_ providerID: String) async {
        guard !busy else { return }
        busy = true
        submittingAdd = true
        message = nil
        messageIsError = false
        defer {
            submittingAdd = false
            busy = false
        }
        let trimmedAlias = newAlias.trimmingCharacters(in: .whitespacesAndNewlines)
        do {
            let updated = try await loader.addAccount(
                provider: providerID,
                directory: newDirectory,
                alias: trimmedAlias.isEmpty ? nil : trimmedAlias
            )
            if let index = providers.firstIndex(where: { $0.providerID == providerID }) {
                providers[index] = updated
            }
            closeAddForm()
            message = nil
            messageIsError = false
            await reloadDirectory(providerID)
        } catch {
            message = error.localizedDescription
            messageIsError = true
        }
    }

    @MainActor private func remove(_ providerID: String, key: String) async {
        guard !busy else { return }
        busy = true
        message = nil
        messageIsError = false
        defer { busy = false }
        do {
            let updated = try await loader.removeAccount(provider: providerID, key: key)
            if let index = providers.firstIndex(where: { $0.providerID == providerID }) {
                providers[index] = updated
            }
            confirmingRemove = nil
            message = nil
            messageIsError = false
            await reloadDirectory(providerID)
        } catch {
            confirmingRemove = nil
            message = error.localizedDescription
            messageIsError = true
        }
    }
}
